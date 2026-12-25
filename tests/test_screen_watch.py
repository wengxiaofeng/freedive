"""One-shot watches never dispatch, including in an acting mode."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from test_brain import make
from test_chatgpt_provider import note, requests, run_memory
from test_codex_feedback import push, screen
from test_codex_session import send
from test_server import frame

from freefall.brain import observation
from freefall.config import Config
from freefall.providers.fake import FakeProvider
from freefall.server.session import Session

WAIT = '{"verdict":"waiting","evidence":""}'
MATCH = '{"verdict":"matched","evidence":"Build succeeded."}'


def test_watch_only_rechecks_changes_and_stops_after_one_match(monkeypatch):
    monkeypatch.setattr(observation, "MIN_INTERVAL", 0.01)
    b, p, backend, decider = make([WAIT, MATCH, "click 1 1"], dry_run=False, max_seconds=2)
    p.stream = Mock(wraps=p.stream)
    first = push(b, screen("grey"))

    async def run():
        job = asyncio.create_task(b.run("持续观察 构建成功后提醒我"))
        async with asyncio.timeout(1):
            while not p.calls:
                await asyncio.sleep(0.001)
            assert b.watching
            push(b, screen("grey"))
            push(b, screen((129, 128, 128)))
            await asyncio.sleep(0.05)
            assert len(p.calls) == 1
            last = push(b, screen("green"))
            result = await job
            assert [c.kwargs["images"] for c in p.stream.call_args_list] == [[first], [last]]
            assert result.status == "done" and result.summary == "Build succeeded."
            assert result.turns == 2 and not result.commands
            assert not b.watching and not b.confirmed and not decider.calls and not backend.posted

    asyncio.run(run())


def test_codex_watch_has_no_planning_tool():
    b, _, backend, _ = make([])
    push(b, screen())

    async def turn(t):
        thread = requests(t, "turn/start")[-1]["threadId"]
        t.from_codex.put_nowait(note("item/agentMessage/delta", threadId=thread, turnId="U", delta=MATCH))
        t.from_codex.put_nowait(note("turn/completed", threadId=thread, turn={"id": "U", "status": "completed"}))

    async def run(p):
        b.provider = p
        return await b.run("/watch the ready indicator")

    result, t = run_memory(turn, run)
    assert result.status == "done" and result.summary == "Build succeeded." and not backend.posted
    assert result.usage["by_stage"] == {"watch": 1}
    assert not requests(t, "thread/start")[0].get("dynamicTools")
    assert requests(t, "turn/start")[0]["outputSchema"]["properties"]["verdict"]["enum"] == ["matched", "waiting"]


@pytest.mark.parametrize(
    "bad",
    [
        "click 1 1",
        MATCH + "\npress enter",
        '{"verdict":"matched","evidence":""}',
        '{"verdict":"complete","evidence":"already done"}',
        WAIT + " " * 5000,
    ],
)
def test_watch_rejects_malformed_or_actionable_responses(bad):
    b, p, backend, _ = make(bad, dry_run=False)
    assert asyncio.run(b.run("/观察 下载完成")).status == "error"
    assert len(p.calls) == 1 and not backend.posted


def test_watch_limits_and_empty_conditions():
    b, p, _, _ = make(WAIT, max_turns=1)
    assert asyncio.run(b.run("/watch")).status == "error"
    p.supports_images = False
    assert asyncio.run(b.run("/watch ready")).status == "error"
    assert not p.calls
    p.supports_images = True
    assert asyncio.run(b.run("/watch ready")).status == "max_turns"
    assert len(p.calls) == 1
    b, p, _, _ = make(WAIT, max_seconds=0.08)
    assert asyncio.run(b.run("/watch ready")).status == "timeout"
    assert len(p.calls) == 1 and not b.ring._waiters


def test_privacy_hold_cancels_a_match_and_requires_new_frame():
    b, p, _, _ = make([], max_seconds=2)
    push(b, screen("red"))
    blocked = False

    async def run():
        nonlocal blocked
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def read(*args):
            if started.is_set():
                return MATCH
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        b.frames_held = lambda: ("private", b.clock.now()) if blocked else None
        p.read_screen = AsyncMock(side_effect=read)
        async with asyncio.timeout(1):
            job = asyncio.create_task(b.run("/watch build"))
            await started.wait()
            blocked = True
            await cancelled.wait()
            blocked = False
            await asyncio.sleep(0.08)
            assert p.read_screen.await_count == 1 and not job.done()
            push(b, screen("blue"))
            result = await job
            assert result.status == "done" and result.turns == 2

    asyncio.run(run())


@pytest.mark.parametrize("stop,mode", [(True, "dry-run"), (False, "dry-run"), (False, "guide"), (False, "background")])
def test_app_announces_matched_condition_once_or_stops_without_sending_commands(monkeypatch, stop, mode):
    async def run():
        started = asyncio.Event()
        provider = FakeProvider()

        async def read(*args):
            started.set()
            if stop:
                await asyncio.Future()
            return MATCH

        provider.read_screen = read
        monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: provider)
        ws = SimpleNamespace(send=AsyncMock())
        s = Session(Config(provider="chatgpt:", decider="local"), ws=ws)
        s.modes.add(mode)
        s.mode = mode
        try:
            async with asyncio.timeout(2):
                s.media(frame())
                await send(s, text="/watch build", expected_task_id="")
                job = s.job
                await started.wait()
                if stop:
                    await send(s, text="停止", expected_task_id=str(s.current))
                    assert s.status == "Paused"
                else:
                    await job
                events = [json.loads(c.args[0]) for c in ws.send.await_args_list]
                assert any(e["type"] == "computer.label.updated" and e["data"]["label"] == "Watching" for e in events)
                if mode == "guide":
                    assert s.guide_history == [("/watch build", "Build succeeded.")]
                assert not s.acted and not any(e["type"] == "computer.commands" for e in events)
                assert [e["data"]["text"] for e in events if e["type"] == "say"] == (
                    [] if stop else ["Build succeeded."]
                )
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("task", ["/watch: ready", "/WATCH：ready", "/观察：ready", "持续观察，ready"])
def test_watch_prefix_never_enters_the_click_planner(task):
    b, _, backend, _ = make("click 20 20\n", dry_run=False)
    assert observation.watch_condition(task) == "ready"
    assert asyncio.run(b.run(task)).status == "error"
    assert not backend.posted


def test_unrelated_text_or_similar_path_is_not_a_watch():
    assert observation.watch_condition("/watchdog") is None
    assert observation.watch_condition("Explain how to use /watch") is None
    assert observation.watch_condition("/watch下载成功") == "下载成功"


def test_stopping_during_last_check_takes_precedence_over_check_limit():
    b, p, _, _ = make([], max_turns=1)

    async def stop(*args):
        b.interrupt("stop")
        return MATCH

    p.read_screen = stop
    assert asyncio.run(b.run("/watch ready")).status == "stopped"


def test_watch_resumes_on_static_screen_after_speech_only():
    b, p, _, _ = make([], max_seconds=1)
    calls = 0

    async def read(*args):
        nonlocal calls
        calls += 1
        if calls == 1:
            release = b.pause_for_speech()
            asyncio.get_running_loop().call_later(0.08, release)
            await asyncio.Future()
        return MATCH

    p.read_screen = read
    assert asyncio.run(b.run("/watch ready")).status == "done" and calls == 2
