"""User corrections and local stop words share a running plan, never a new task."""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from freefall.audio.local_speech import LocalSpeechError
from freefall.audio.stt import MissingSTTKey, SpeechOff
from freefall.brain.loop import RunResult
from freefall.config import Config
from freefall.providers.fake import FakeProvider
from freefall.server.dispatch import SessionBrain
from freefall.server.session import HEADER, Session
from test_early_stt import CountingSTT, quiet, voiced
from test_server import frame


async def send(session, kind="input.text.append", **data):
    await session.receive(json.dumps({"type": kind, "data": data}))


def audio(session, pcm):
    session.media(HEADER.pack(2, 0.5, 1) + pcm)


def test_a_pending_steer_does_not_block_escape_or_session_cleanup(monkeypatch):
    async def run():
        started, steering, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
        received = []

        class Planner(FakeProvider):
            can_steer = True

            def for_task(self):
                return self

            async def stream(self, *args, **kwargs):
                started.set()
                await asyncio.Future()
                yield "click 1 1\n"

            async def steer(self, text, **kwargs):
                received.append(text)
                steering.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()

        planner = Planner()
        planner.aclose = AsyncMock()
        monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
        s = Session(Config(provider="chatgpt:", decider="local"), ws=SimpleNamespace(send=AsyncMock()))
        try:
            async with asyncio.timeout(3):
                s.media(frame())
                await send(s, text="find the report", expected_task_id="")
                await started.wait()
                await send(s, text="last week", expected_task_id=str(s.current))
                await steering.wait()
                await send(s, "computer.input.nack", scope="escape")
                assert "last week" in received[0] and cancelled.is_set()
                assert not s.turn_busy() and s.status == "Paused" and not s.acted
                planner.aclose.assert_awaited_once()
        finally:
            await s.close()

    asyncio.run(run())


@asynccontextmanager
async def running(monkeypatch, *, user=True, provider="chatgpt:", stt="whisper-local"):
    ready, finish = asyncio.Event(), asyncio.Event()

    async def plan(brain, text):
        ready.set()
        await finish.wait()
        return RunResult("done", summary="found")

    steer = Mock(return_value=True)
    monkeypatch.setattr(SessionBrain, "run", plan)
    monkeypatch.setattr(SessionBrain, "steer", steer)
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: FakeProvider())
    s = Session(Config(provider=provider, decider="local", stt=stt), ws=SimpleNamespace(send=AsyncMock()))
    s.target_app, s.capture_mode, s.capabilities = "Fixture", "app", {"routines"}
    try:
        async with asyncio.timeout(3):
            await s.start("find the report", user=user)
            await ready.wait()
            yield s, steer, finish
    finally:
        await s.close()


@pytest.mark.parametrize("provider", ["chatgpt:", "codex:example"])
def test_corrections_share_the_user_job_and_disable_recording(monkeypatch, provider):
    async def run():
        async with running(monkeypatch, provider=provider) as (s, steer, _):
            job, key = s.job, str(s.current)
            assert s.planning.recording is not None
            await send(s, text="use last week", expected_task_id=key)
            await send(s, text="(noise) in Chinese", spoken=True, expected_task_id=key)
            await send(s, text="no attachments")  # legacy client
            assert steer.call_args_list == [call("use last week"), call("in Chinese"), call("no attachments")]
            assert s.job is job and not job.done() and s.planning.recording is None
            assert len(s.tasks.list()) == 1
            await send(s, text="取消", expected_task_id=key)
            assert job.cancelled() and s.status == "Paused" and steer.call_count == 3

    asyncio.run(run())


@pytest.mark.parametrize("user, provider", [(False, "chatgpt:"), (True, "fake")])
def test_others_tasks_and_other_providers_keep_busy_behavior(monkeypatch, user, provider):
    async def run():
        async with running(monkeypatch, user=user, provider=provider) as (s, steer, _):
            with pytest.raises(ValueError, match="busy"):
                await send(s, text="use last week")
            steer.assert_not_called()

    asyncio.run(run())


def test_replay_routine_live_and_rejected_corrections_cannot_become_user_input(monkeypatch):
    async def run():
        async with running(monkeypatch) as (s, steer, _):
            s.routines = {"weekly": object()}
            for data in [
                dict(text="stop", replay=True),
                dict(text="run weekly", routine_only=True),
                dict(text="run weekly"),
            ]:
                with pytest.raises(ValueError, match="busy"):
                    await send(s, **data)
            s.live = object()
            try:
                with pytest.raises(ValueError, match="busy"):
                    await send(s, text="use another date")
            finally:
                s.live = None
            steer.assert_not_called()
            steer.return_value = False
            with pytest.raises(ValueError, match="busy"):
                await send(s, text="too late")
            assert s.planning.recording is not None and len(s.tasks.list()) == 1

    asyncio.run(run())


@pytest.mark.parametrize("word", ["停止。", "取消", "Stop!"])
def test_whole_local_stop_ends_the_job_while_the_keys_are_down(monkeypatch, word):
    stt = CountingSTT(text=word)
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *_: stt)

    async def run():
        async with running(monkeypatch) as (s, steer, _):
            audio(s, voiced(600) + quiet(300))
            await s.early._task
            assert s.status == "Paused" and s.job.cancelled()
            # Speech after the stop is part of that same recording.
            audio(s, voiced(500) + quiet(300))
            assert not s.audio and s.early is None
            await send(s, "input.audio.end")
            assert len(stt.calls) == 1 and len(s.tasks.list()) == 1
            steer.assert_not_called()
            audio(s, voiced(200))
            assert s.audio  # the next press works

    asyncio.run(run())


@pytest.mark.parametrize("release", ["held", "early_in_flight", "no_pause"])
def test_a_local_stop_cancels_both_the_planner_and_an_earlier_transcription(monkeypatch, release):
    async def run():
        async with running(monkeypatch) as (s, steer, _):
            first = asyncio.Event()
            calls = []

            async def transcribe(pcm, rate):
                calls.append(len(pcm))
                if len(calls) == 1:
                    first.set()
                    await asyncio.Future()
                return "停止"

            monkeypatch.setattr("freefall.server.session.make_stt", lambda *_: SimpleNamespace(transcribe=transcribe))
            audio(s, voiced(100))
            await send(s, "input.audio.end", recording_id="A")
            await first.wait()
            previous = s.transcription
            audio(s, voiced(300) + (b"" if release == "no_pause" else quiet(300)))
            if release == "held":
                await s.early._task
                await send(s, "input.audio.end", recording_id="B")
            else:
                await send(s, "input.audio.end", recording_id="B")
                await asyncio.gather(*s._stop_checks)
            await asyncio.sleep(0)  # completed-task callbacks remove the stop check
            assert s.job.cancelled() and previous.cancelled() and s.status == "Paused"
            assert len(calls) == 2 and not s._stop_checks and not s.audio
            steer.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize("word", ["stop the timer", "换成上周"])
def test_only_stop_can_overtake_a_pending_transcript(monkeypatch, word):
    async def run():
        async with running(monkeypatch) as (s, steer, _):
            release, recognized = asyncio.Event(), asyncio.Event()
            s.emit = AsyncMock()

            async def transcribe(pcm):
                if pcm == voiced(100):
                    await release.wait()
                    return "first request"
                recognized.set()
                return word

            s.transcribe = transcribe
            audio(s, voiced(100))
            await send(s, "input.audio.end")
            audio(s, voiced(200))
            await send(s, "input.audio.end")
            await recognized.wait()
            assert s.planning.speech_paused
            steer.assert_not_called()
            release.set()
            await asyncio.gather(s.transcription, *s._stop_checks)
            assert steer.call_args_list == [call("first request"), call(word)]
            assert not s.planning.speech_paused
            s.emit.assert_not_awaited()

    asyncio.run(run())


def test_reactivation_discards_pcm_still_on_its_way_from_the_old_run(monkeypatch):
    async def run():
        async with running(monkeypatch) as (s, steer, _):
            stt = CountingSTT(text="停止")
            monkeypatch.setattr("freefall.server.session.make_stt", lambda *_: stt)
            key, previous = s.current, s.job
            audio(s, voiced(100))
            await send(s, "task.activate", task_id=key)
            s.media(frame())
            while not s.can_steer():
                await asyncio.sleep(0)
            assert previous.cancelled()
            # The id did not change. Only the recording boundary tells the
            # old speech apart from a stop meant for the reactivated task.
            audio(s, voiced(300) + quiet(300))
            assert not s.audio and not s.early
            await send(s, "input.audio.end", expected_task_id=str(key))
            assert not s.job.done() and not stt.calls
            steer.assert_not_called()
            audio(s, voiced(300) + quiet(300))
            await s.early._task
            assert s.job.cancelled() and len(stt.calls) == 1

    asyncio.run(run())


def test_escape_cancels_a_pending_stop_check_and_clears_the_recording_boundary(monkeypatch):
    async def run():
        async with running(monkeypatch) as (s, steer, _):
            started = asyncio.Event()

            async def transcribe(pcm):
                if pcm == voiced(200):
                    started.set()
                await asyncio.Future()

            s.transcribe = transcribe
            for ms in (100, 200):
                audio(s, voiced(ms))
                await send(s, "input.audio.end")
            await started.wait()
            (check,) = s._stop_checks
            audio(s, voiced(100))
            await send(s, "computer.input.nack", scope="escape")
            assert s.transcription.cancelled() and check.cancelled() and s.job.cancelled()
            assert not s._stop_checks and not s.audio and not s.early
            # Escape cancels the recording on the client: no end follows.
            audio(s, voiced(100))
            assert s.audio == voiced(100)
            steer.assert_not_called()

    asyncio.run(run())


def test_stop_in_a_sentence_waits_for_release_and_uses_the_same_local_transcript(monkeypatch):
    stt = CountingSTT(text="stop the timer")
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *_: stt)

    async def run():
        async with running(monkeypatch) as (s, steer, _):
            audio(s, voiced(600) + quiet(300))
            await s.early._task
            steer.assert_not_called()
            await send(s, "input.audio.end", expected_task_id=str(s.current))
            await s.transcription
            steer.assert_called_once_with("stop the timer")
            assert len(stt.calls) == 1 and not s.job.done()

    asyncio.run(run())


@pytest.mark.parametrize("spec, mode", [("openai:test", "auto"), ("whisper-local", "off")])
def test_no_extra_transcription_for_hosted_stt_or_disabled_early_stt(monkeypatch, spec, mode):
    stt = CountingSTT(text="stop")
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *_: stt)

    async def run():
        async with running(monkeypatch, stt=spec) as (s, steer, _):
            s.cfg.stt_early = mode
            audio(s, voiced(600) + quiet(300))
            assert not s.job.done() and s.early is None and not stt.calls
            await send(s, "input.audio.end")
            await s.transcription
            assert s.job.cancelled() and len(stt.calls) == 1
            steer.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize("tail_ms", [10, 60])
def test_more_speech_invalidates_an_in_flight_stop_word(monkeypatch, tail_ms):
    stt = CountingSTT(text="stop")
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *_: stt)

    async def run():
        async with running(monkeypatch) as (s, steer, _):
            audio(s, voiced(600) + quiet(300))
            audio(s, voiced(tail_ms))
            await s.early._task
            assert not s.job.done()
            stt.text = "stop the timer"
            await send(s, "input.audio.end")
            await s.transcription
            steer.assert_called_once_with("stop the timer")

    asyncio.run(run())


def test_expected_task_guards_text_apple_fallback_and_audio_even_after_completion(monkeypatch):
    async def run():
        async with running(monkeypatch) as (s, steer, finish):
            key = str(s.current)
            await send(s, text="later", expected_task_id="")
            await send(s, text="stop", spoken=True, expected_task_id="999")
            audio(s, voiced(100))
            await send(s, "input.audio.end", expected_task_id="999")
            assert not s.audio and not s.early and s.transcription is None
            audio(s, voiced(100))
            finish.set()
            await s.job
            await send(s, "input.audio.end")  # legacy, bound to the run by the first packet
            await send(s, text="change that", spoken=True, expected_task_id=key)
            assert not s.audio and s.transcription is None
            assert not s.turn_busy() and len(s.tasks.list()) == 1
            steer.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize("word", ["stop", "change the date", None])
def test_recognition_finishing_after_reactivation_cannot_revise_or_stop_the_new_run(monkeypatch, word):
    async def run():
        async with running(monkeypatch, stt="off") as (s, steer, finish):
            started, release = asyncio.Event(), asyncio.Event()

            async def transcribe(pcm):
                started.set()
                await release.wait()
                if word is None:
                    raise RuntimeError("STT is unavailable")
                return word

            s.transcribe = transcribe
            key = s.current
            audio(s, voiced(100))
            await send(s, "input.audio.end")
            await started.wait()
            finish.set()
            await s.job
            finish.clear()
            await send(s, "task.activate", task_id=key)
            release.set()
            await s.transcription
            assert s.current == key and not s.job.done()
            assert not s.last_error  # a late failure never requests Apple fallback
            steer.assert_not_called()

    asyncio.run(run())


def test_escape_immediately_after_release_drops_the_unclaimed_early_run(monkeypatch):
    stt = CountingSTT(text="stale", delay=30)
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *_: stt)

    async def run():
        async with running(monkeypatch) as (s, steer, _):
            audio(s, voiced(600) + quiet(300))
            early = s.early._task
            await send(s, "input.audio.end")
            await send(s, "computer.input.nack", scope="escape")
            await asyncio.gather(early, return_exceptions=True)
            assert early.cancelled() and not s.audio and s.early is None
            steer.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize(
    "failure",
    [SpeechOff(), MissingSTTKey("openai:stt"), LocalSpeechError("No model", "missing"), OSError("unavailable")],
)
def test_fallback_echoes_the_failed_recording_after_another_release(monkeypatch, failure):
    async def run():
        async with running(monkeypatch, stt="off") as (s, steer, _):
            started, release = asyncio.Event(), asyncio.Event()

            async def transcribe(pcm):
                started.set()
                await release.wait()
                raise failure

            s.transcribe = transcribe
            s.emit = AsyncMock()
            audio(s, voiced(100))
            await send(s, "input.audio.end", recording_id="A")
            await started.wait()
            audio(s, voiced(200))
            await send(s, "input.audio.end", recording_id="B")
            release.set()
            await s.transcription
            busy, fallback = [event.kwargs for event in s.emit.await_args_list]
            assert busy["code"] == "audio_busy" and "recording_id" not in busy
            assert fallback["speech_fallback"] is True and fallback["recording_id"] == "A"
            # A legacy client omits the id. Do not reuse either earlier one.
            audio(s, voiced(100))
            await send(s, "input.audio.end")
            await s.transcription
            old = s.emit.await_args.kwargs
            assert old["speech_fallback"] is True and "recording_id" not in old
            steer.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize("invalid", ["", "x" * 65, None, 1, True])
def test_malformed_recording_id_drops_the_entire_utterance(monkeypatch, invalid):
    async def run():
        async with running(monkeypatch, stt="off") as (s, steer, _):
            s.transcribe = AsyncMock(return_value="another week")
            audio(s, voiced(100))
            with pytest.raises(ValueError, match="recording id"):
                await send(s, "input.audio.end", recording_id=invalid)
            assert not s.audio and s.transcription is None
            audio(s, voiced(200))
            await send(s, "input.audio.end", recording_id="x" * 64)
            await s.transcription
            s.transcribe.assert_awaited_once_with(voiced(200))
            steer.assert_called_once_with("another week")

    asyncio.run(run())
