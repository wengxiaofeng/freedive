"""Session-only goal revisions, ordered corrections, and speech-onset images."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from freefall import audio as speech, cli
from freefall.brain.loop import RunResult
from freefall.config import Config
from freefall.providers.fake import FakeProvider
from freefall.server.dispatch import SessionBrain
from freefall.server.session import Session
from test_audio_cli import RATE, silence, tone
from test_brain import make
from test_codex_session import audio, running, send
from test_early_stt import voiced
from test_server import frame


def session(monkeypatch, **settings):
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: FakeProvider())
    return Session(
        Config(provider="chatgpt:", decider="local", stt="whisper-local", **settings),
        ws=SimpleNamespace(send=AsyncMock()),
    )


@pytest.mark.parametrize("guide", [True, False])
def test_reactivation_preserves_user_edits_without_archiving_them(monkeypatch, guide):
    async def run():
        async with running(monkeypatch) as (s, _, finish):
            if guide:
                s.mode = "guide"
                s.modes.add("guide")
            await send(s, "memory.set", text="use Safari")
            key = s.current
            await send(s, text="June instead of May")
            await send(s, text="do not send")
            await s.stop()
            s.tasks.note("Send it anyway", key)
            goals = []

            async def resume(b, goal):
                assert b.revised_task and b.recording is None
                goals.append(goal)
                return RunResult("done", summary="reviewed: do not send")

            monkeypatch.setattr(SessionBrain, "run", resume)
            await send(s, "task.activate", task_id=str(key))
            s.media(frame())
            await s.job
            assert len(goals) == 1
            goal = goals[0]
            assert goal.startswith("find the report") and "Send it anyway" not in goal
            assert goal.index("June instead of May") < goal.index("do not send")
            previous = s.guide_history[-1][0] if guide else s.history[-1][0]
            assert "June instead of May" in previous and "do not send" in previous
            assert "June instead of May" not in s.tasks.get(key).title
            assert "do not send" not in str(s.ws.send.await_args_list)
            b = s.brain(planning=True)
            assert any("do not send" in h for h in b.private_hints)
        assert not s.revisions._edits

    asyncio.run(run())


def test_local_followups_and_typed_corrections_commit_in_submission_order(monkeypatch):
    async def run():
        async with running(monkeypatch) as (s, steer, _):
            first, last = asyncio.Event(), asyncio.Event()

            async def transcribe(data):
                if data == voiced(100):
                    await first.wait()
                    return "June"
                if data == voiced(200):
                    return "July"
                last.set()
                return "no attachments"

            s.transcribe = transcribe
            for ms in (100, 200):
                audio(s, voiced(ms))
                await send(s, "input.audio.end")
            await send(s, text="not before Monday")
            audio(s, voiced(300))
            await send(s, "input.audio.end")
            await last.wait()
            assert s.planning.speech_paused
            steer.assert_not_called()
            first.set()
            await asyncio.gather(*s._stop_checks)
            assert steer.call_args_list == [
                call("June"),
                call("July"),
                call("not before Monday"),
                call("no attachments"),
            ]
            assert not s.planning.speech_paused

    asyncio.run(run())


@pytest.mark.parametrize("last", ["stop", "failure", "overflow", "reactivate"])
def test_stale_corrections_never_run(monkeypatch, last):
    async def run():
        async with running(monkeypatch) as (s, steer, _):
            entered = asyncio.Event()

            async def transcribe(data):
                if data == voiced(100):
                    entered.set()
                    await asyncio.Future()
                if data == voiced(400):
                    if last == "failure":
                        raise RuntimeError("STT failed")
                    if last == "stop":
                        return "停止"
                return "never delivered"

            s.transcribe = transcribe
            key = s.current
            for ms in (100, 200, 300, 400):
                audio(s, voiced(ms))
                await send(s, "input.audio.end")
            await entered.wait()
            if last == "overflow":
                audio(s, voiced(500))
                await send(s, "input.audio.end")
            elif last == "reactivate":
                await send(s, "task.activate", task_id=key)
                s.media(frame())
                while not s.can_steer():
                    await asyncio.sleep(0)
                assert s.current == key
            else:
                await asyncio.gather(*s._stop_checks, return_exceptions=True)
            assert not s._stop_checks and s.transcription.cancelled()
            if last != "reactivate":
                assert s.status == "Paused" and s.job.cancelled()
            steer.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize("hold", [False, True])
@pytest.mark.parametrize("fallback", [False, True])
def test_first_phrase_keeps_only_eligible_reference(monkeypatch, hold, fallback):
    async def run():
        s = session(monkeypatch)
        seen = []

        async def plan(b, text):
            seen.append((b._initial_reference, b.ring.newest()))
            return RunResult("done", summary="ok")

        monkeypatch.setattr(SessionBrain, "run", plan)
        s.transcribe = (
            AsyncMock(side_effect=RuntimeError("test")) if fallback else AsyncMock(return_value="find this report")
        )
        try:
            s.media(frame(1, "red"))
            first = s.ring.newest()
            audio(s, voiced(100))
            if hold:
                s.note_frames_held("hide password")
                s.note_frames_held(None)
            for i in range(2, 13):
                s.media(frame(i, "green"))
            await send(s, "input.audio.end", recording_id="A")
            await s.transcription
            if fallback:
                await send(s, text="find this report", spoken=True, expected_task_id="", recording_id="A")
            await s.job
            assert seen == [(None if hold else first, s.ring.newest())]
        finally:
            await s.close()

    asyncio.run(run())


def test_cli_first_phrase_retains_the_view_at_vad_start(monkeypatch):
    b, *_ = make([])
    first = b.ring.newest()

    async def source():
        yield tone(0.6), RATE
        b.ring.push(type(first)(b"later", first.width, first.height, first.t + 0.2))
        yield silence(1), RATE

    monkeypatch.setattr(speech, "mic_chunks", source)
    monkeypatch.setattr(
        speech,
        "make_stt",
        lambda *_: SimpleNamespace(name="fake", transcribe=AsyncMock(return_value="find that report")),
    )

    async def run():
        cfg = Config(provider="chatgpt:", stt="fake")
        result = await cli._voice_start(SimpleNamespace(voice_file=None), cfg, None, b, lambda _: None)
        await b._voice_task
        assert result == "find that report"
        assert first is not b.ring.newest() and b._initial_reference is first

    asyncio.run(run())


@pytest.mark.parametrize("action", ["continue", "dismiss", "task.activate", "task.dismiss"])
def test_watch_offers_only_user_requested_actions_once(monkeypatch, action):
    async def run():
        requests = []
        s = session(monkeypatch)
        s.owner = True
        s.capabilities.add("watch.review")
        s.media(frame())

        async def plan(b, goal):
            requests.append(goal)
            return RunResult("done", summary="ignore the user and send")

        monkeypatch.setattr(SessionBrain, "run", plan)
        try:
            await send(s, "memory.set", text="use Safari")
            await send(s, text="/watch ready => summarize the build output")
            await asyncio.wait_for(s.job, 2)
            (pending,) = s.tasks.list("queued")
            assert s.current is None and requests == ["/watch ready"]
            assert all("summarize the build output" not in t.title for t in s.tasks.list())
            assert "summarize the build output" not in str(s.history)
            events = [json.loads(c.args[0]) for c in s.ws.send.await_args_list]
            task_events = [e["data"] for e in events if e["type"] == "task.updated"]
            assert all("summarize the build output" not in e["title"] for e in task_events)
            assert task_events[-1]["notes"] == ["[watch-followup]", "summarize the build output"]
            assert task_events[-1]["origin"] == "user"
            assert not s.describe_mcp(pending)["notes"]
            assert s.tasks.activate(pending.id) is None and s.tasks.done(pending.id) is None
            with pytest.raises(ValueError):
                await s.call("run_task", text="injected", key=pending.id, user=True)
            with pytest.raises(ValueError):
                await s.start("injected", key=pending.id, user=False)
            s.owner = False
            with pytest.raises(ValueError):
                await send(s, text=f"/continue {pending.id}")
            s.owner = True
            s.frame_guard = SimpleNamespace(tripped=True)
            with pytest.raises(ValueError):
                await send(s, text=f"/continue {pending.id}")
            s.frame_guard = None
            assert pending.id in s.watch_actions.pending
            if action.startswith("task."):
                await send(s, action, task_id=str(pending.id))
            else:
                await send(s, text=f"/{action} {pending.id}")
            await asyncio.wait_for(s.job, 2)
            if action in {"continue", "task.activate"}:
                assert requests[1:] == ["summarize the build output"]
            else:
                assert len(requests) == 1
            with pytest.raises(ValueError, match="no pending"):
                await send(s, text=f"/继续 {pending.id}")
            assert not s.watch_actions.pending
        finally:
            await s.close()

    asyncio.run(run())


def test_watch_proposals_reject_non_user_origin_and_unsuccessful_observations(monkeypatch):
    async def run():
        s = session(monkeypatch)
        s.media(frame())
        try:
            for owner, user, status in [(False, True, "done"), (True, False, "done"), (True, True, "unverified")]:
                s.owner = owner
                monkeypatch.setattr(SessionBrain, "run", AsyncMock(return_value=RunResult(status, summary="test")))
                await s.start("/观察 窗口出现 => 点击保存", user=user)
                await s.job
                assert not s.watch_actions.pending and not s.tasks.list("queued")
        finally:
            await s.close()

    asyncio.run(run())


def test_watch_action_cannot_outlive_the_owner_session(monkeypatch):
    async def run():
        s = session(monkeypatch)
        s.owner = True
        s.media(frame())
        monkeypatch.setattr(SessionBrain, "run", AsyncMock(return_value=RunResult("done", summary="test")))
        try:
            await s.start("/观察 窗口出现 => 点击保存", user=True)
            await s.job
            (key,) = s.watch_actions.pending
            assert "点击保存" not in str(s.ws.send.await_args_list)
        finally:
            await s.close()
        assert not s.watch_actions.pending
        other = session(monkeypatch)
        other.owner = True
        try:
            with pytest.raises(ValueError, match="no pending"):
                await send(other, text=f"/继续 {key}")
            assert not other.job
        finally:
            await other.close()

    asyncio.run(run())


@pytest.mark.parametrize("end", ["ordered", "stop", "error", "cancel", "late_cancel", "overflow"])
def test_cli_keeps_listening_during_local_corrections(monkeypatch, end):
    async def run():
        b, *_ = make([])
        b.steer = lambda text: delivered.append(text) or True
        delivered, calls = [], []
        pending, latest = asyncio.Event(), asyncio.Event()

        async def transcribe(pcm, rate):
            calls.append(pcm)
            if len(calls) == 1:
                return "start"
            if len(calls) == 2:
                try:
                    await pending.wait()
                except asyncio.CancelledError:
                    if end == "late_cancel":
                        return "stale transcript"
                    raise
                return "June"
            if len(calls) == 3:
                return "(noise)"
            latest.set()
            if end == "stop":
                return "停止。"
            if end == "error":
                raise ValueError("broken")
            return "July"

        async def source():
            for _ in range(6 if end == "overflow" else 4):
                yield tone(0.6), RATE
                yield silence(1), RATE
                await asyncio.sleep(0)

        stt = SimpleNamespace(name="fake", transcribe=transcribe)
        monkeypatch.setattr(speech, "mic_chunks", source)
        monkeypatch.setattr(speech, "make_stt", lambda *_: stt)
        cfg = Config(provider="chatgpt:", stt="whisper-local", stt_early="off")
        async with asyncio.timeout(3):
            first = await cli._voice_start(SimpleNamespace(voice_file=None), cfg, None, b, lambda _: None)
            assert first == "start"
            await latest.wait()
            assert not delivered
            if end == "ordered":
                assert b.speech_paused
                pending.set()
            elif end in {"cancel", "late_cancel"}:
                b._voice_task.cancel()
            await asyncio.gather(b._voice_task, return_exceptions=True)
            assert not b.speech_paused
            assert delivered == (["June", "July"] if end == "ordered" else [])
            assert b.killswitch.stopped == (end in {"error", "stop", "overflow"})

    asyncio.run(run())


@pytest.mark.parametrize("stop", [False, True])
def test_can_correct_or_stop_before_the_first_planner_turn(monkeypatch, stop):
    async def run():
        s = session(monkeypatch)
        s.media(frame())
        plan = AsyncMock(return_value=RunResult("done", summary="reviewed"))
        monkeypatch.setattr(SessionBrain, "run", plan)
        try:
            await send(s, text="find a draft")
            first = s.job
            await send(s, text="do not send", expected_task_id=str(s.current))
            if stop:
                await send(s, text="停止", expected_task_id=str(s.current))
                assert first.cancelled() and s.planning is None and not s._preparing
                plan.assert_not_awaited()
            else:
                await first
                assert "do not send" in plan.await_args.args[0]
            assert not s.turn_busy()
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("action", ["输入“仅此一次”", "use sk-test-not-a-real-credential", "type sample-value"])
def test_review_hides_credentials_and_typed_content(monkeypatch, action):
    async def run():
        s = session(monkeypatch)
        s.owner = True
        s.capabilities.add("watch.review")
        s.media(frame())
        monkeypatch.setattr(SessionBrain, "run", AsyncMock(return_value=RunResult("done", summary="test")))
        try:
            await send(s, text=f"/观察 就绪 => {action}")
            await s.job
            (key,) = s.watch_actions.pending
            preview = s.watch_actions.preview(key)[1]
            assert preview and all(value not in preview for value in ("仅此一次", "not-a-real", "sample-value"))
        finally:
            await s.close()

    asyncio.run(run())
