"""A local color watch is a single capability-bound operation, never an executable script."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from brain_host import as_brain_host
from test_server import ack, client, frame, send, until

from freefall.brain import updates
from freefall.commands import MUTATING, Command, LineParser, Rejected, parse_line
from freefall.providers.fake import FakeProvider
from freefall.server.dispatch import WireSink
from freefall.visual_trigger import parse_trigger

WINDOW = dict(platform="macos", target_app="Fixture", capture="app", capabilities=["watch.color"])
CONDITION = dict(type="color_ratio", color="#aB32cD", min_ratio=0.55, tolerance=15, region=[0.1, 0.2, 0.7, 0.6])


def watch(action="pause", **kwargs):
    spec = dict(
        condition=CONDITION, on_match=action, start_action="play" if action == "pause" else "none", timeout_ms=30000
    )
    spec.update(kwargs)
    return "watch_until " + json.dumps(spec)


@pytest.mark.parametrize("action,verb", [("pause", "watch_until"), ("notify", "watch_notify")])
def test_only_enabled_planner_accepts_watch_as_first_command(action, verb):
    line = watch(action)
    assert parse_line(line) is None
    assert isinstance(LineParser().feed(line + "\n")[0], Rejected)
    parser = LineParser(visual_trigger=True)
    assert not parser.feed(line[:15])
    (cmd,) = parser.feed(line[15:] + "\n")
    assert isinstance(cmd, Command) and cmd.verb == verb and cmd.args == parse_trigger(line)
    assert (verb in MUTATING) == (action == "pause")
    assert isinstance(parser.feed(line + "\n")[0], Rejected)
    assert isinstance(LineParser(visual_trigger=True).feed("wait 2\n" + line + "\n")[1], Rejected)
    assert not LineParser(visual_trigger=True).feed("<think>" + line + "</think>\n")


@pytest.mark.parametrize("timeout,tolerance,ratio", [(500, 0, 0.01), (60000, 60, 1)])
def test_exact_boundaries_and_optional_fields(timeout, tolerance, ratio):
    spec = dict(
        condition=dict(type="color_ratio", color="#129c3a", min_ratio=ratio, tolerance=tolerance),
        on_match="notify",
        timeout_ms=timeout,
    )
    assert parse_trigger("watch_until " + json.dumps(spec)) == spec


@pytest.mark.parametrize(
    "overrides",
    [{"timeout_ms": n} for n in (499, 60001, 500.0, True, "500", None)]
    + [
        {"start_action": "open"},
        {"on_match": "press"},
        {"start_action": "play", "on_match": "notify"},
        {"script": "run"},
        {"condition": None},
        {"condition": []},
    ],
)
def test_reject_unsupported_action_fields_and_durations(overrides):
    assert parse_trigger(watch(**overrides)) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"type": "script"},
        {"callback": "click"},
        {"color": "red"},
        {"color": "#11223344"},
        {"color": "#GGFF00"},
        {"color": ["#FFFFFF"]},
        {"tolerance": True},
        {"tolerance": 61},
        {"tolerance": -1},
        {"min_ratio": True},
        {"min_ratio": 0.009},
        {"min_ratio": 1.01},
        {"min_ratio": float("nan")},
        {"min_ratio": float("inf")},
        {"region": [0, 0, 1]},
        {"region": [False, 0, 1, 1]},
        {"region": [0, 0, 0, 1]},
        {"region": [0.5, 0, 0.6, 1]},
        {"region": [0, -0.1, 1, 1]},
        {"region": [0, 1, 1, 0]},
        {"region": [0, 0.9, 1, 0.2]},
    ],
)
def test_reject_invalid_color_or_region(overrides):
    assert parse_trigger(watch(condition=CONDITION | overrides)) is None


def test_reject_noncanonical_or_ambiguous_input():
    line = watch()
    for invalid in (
        line.replace('{"condition":', '{"on_match":"pause","condition":'),
        line.replace('{"type":', '{"color":"#112233","type":'),
        line + "\npress space",
        line + "\t",
        line.replace(" ", " " * 1024),
        "watch_until []",
        "watch_until {",
    ):
        assert parse_trigger(invalid) is None


@pytest.mark.parametrize(
    "mode,options",
    [
        ("background", {}),
        ("background", {"target_app": None}),
        ("background", {"capture": "screen"}),
        ("background", {"platform": "windows"}),
        ("background", {"capabilities": []}),
        ("dry-run", {}),
    ],
)
def test_client_capability_scope(mode, options):
    async def run():
        async with client(mode, **(WINDOW | options)) as (_, s):
            expected = mode == "background" and not options
            assert s.supports_trigger() is expected
            cfg = s.brain_config()
            assert cfg.visual_trigger is expected
            assert ("watch_until " in cfg.planner_prompt("pixels", pointer=False, elements=False)) is expected

    asyncio.run(run())


def start(s, line, max_seconds=20):
    planner = FakeProvider(script=[line + '\nclick 10 10\ndone "premature"\n', 'done "checked"\n'])
    planner.for_task = lambda: planner
    planner.can_steer = True
    planner.finish_commands = Mock()
    planner.close_batch = Mock()
    planner.steer = AsyncMock(return_value=True)
    planner.aclose = AsyncMock()
    brain = s.brain(planning=True, model=planner)
    brain.cfg.max_turns = 2
    brain.cfg.max_seconds = max_seconds
    brain.cfg.verify_done = False
    brain.cfg.app_response_timeout_s = 0.01
    task = asyncio.create_task(brain.run("Find the requested color in the shared window"))
    return brain, planner, task


async def receipt(ws, cmd, watch_state):
    await send(
        ws,
        "computer.command.results",
        results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True, observed={"watch": watch_state})],
    )


@pytest.mark.parametrize("action,expected", [("pause", "paused"), ("notify", "matched")])
def test_client_owns_watch_during_motion_and_only_receipt_releases_planner(monkeypatch, action, expected):
    as_brain_host(monkeypatch, "macos")
    monkeypatch.setattr(updates, "SETTLE_S", 0.001)

    async def run():
        async with client("background", **WINDOW) as (ws, s):
            duration = 60000 if action == "pause" else 1000
            brain, planner, task = start(s, watch(action, timeout_ms=duration))
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            spec = parse_trigger(cmd["line"])
            assert spec["condition"] == CONDITION and spec["on_match"] == action
            if duration > 20000:
                assert 500 <= spec["timeout_ms"] <= 20000
            else:
                assert spec["timeout_ms"] == duration
            for seq in range(18, 48):
                await ws.send(frame(seq, "blue" if seq % 2 else "orange"))
                await send(ws, "media.frame.meta", seq=seq, display=7)
                await asyncio.sleep(0.002)
            assert s.awaiting_receipt == cmd["cmd_id"] and len(planner.calls) == 1
            assert not task.done() and not brain.interrupted.is_set()
            planner.steer.assert_not_awaited()
            await receipt(ws, cmd, expected)
            (last,) = (await until(ws, "computer.commands"))["cmds"]
            assert last["line"] == 'done "checked"'
            await ack(ws, last)
            result = await task
            assert result.status == "done" and result.turns == 2 and len(planner.calls) == 2
            stages = result.usage["by_stage"]
            assert stages["plan"] == 2 and "update" not in stages
            feedback = planner.calls[1]["messages"][-1].content
            assert ("verified paused" if expected == "paused" else "No input was performed") in feedback
            assert not s.pending

    asyncio.run(asyncio.wait_for(run(), 5))


@pytest.mark.parametrize("action,wrong", [("pause", "matched"), ("notify", "paused"), ("pause", None)])
def test_generic_success_or_wrong_watch_proof_cannot_confirm(monkeypatch, action, wrong):
    as_brain_host(monkeypatch, "macos")

    async def run():
        async with client("background", **WINDOW) as (ws, s):
            brain, planner, task = start(s, watch(action))
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            if wrong is None:
                await ack(ws, cmd)
            else:
                await receipt(ws, cmd, wrong)
            result = await task
            assert result.status == "stopped" and len(planner.calls) == 1
            assert brain.timings[0].extra["error"] == "watch_unverified"
            assert not s.acted and not s.pending

    asyncio.run(asyncio.wait_for(run(), 5))


@pytest.mark.parametrize("reason", ["stop", "correct"])
@pytest.mark.parametrize("action", ["pause", "notify"])
def test_inflight_watch_receives_cancellation(monkeypatch, reason, action):
    as_brain_host(monkeypatch, "macos")

    async def run():
        async with client("background", **WINDOW) as (ws, s):
            brain, planner, task = start(s, watch(action))
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            if reason == "stop":
                task.cancel()
            else:
                assert brain.steer("Change of plan")
            await until(ws, "watch.cancel", cmd_id=cmd["cmd_id"])
            assert cmd["cmd_id"] not in s.pending and not s.acted
            if reason == "stop":
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                result = await task
                assert result.status == "stopped" and not s.acted
            planner.steer.assert_not_awaited()

    asyncio.run(asyncio.wait_for(run(), 5))


@pytest.mark.parametrize("reason", ["stop", "hold", "deadline"])
def test_watch_revoked_before_request_task_runs_sends_nothing(reason):
    async def run():
        session = SimpleNamespace(
            clock=Mock(), sent_cmd_id=None, request=AsyncMock(), emit=AsyncMock(), frame_hold=Mock(return_value=None)
        )
        sink = WireSink(session)
        sink.time_left = lambda: 5

        def revoke():
            if reason == "hold":
                session.frame_hold.return_value = "held"
            elif reason == "deadline":
                sink.time_left = lambda: 0
            else:
                sink.stopping = lambda: True

        asyncio.get_running_loop().call_soon(revoke)
        assert await sink._trigger_receipt({"cmd_id": "watch"}, object(), 5000) is None
        session.request.assert_not_awaited()
        session.emit.assert_not_awaited()
        assert session.sent_cmd_id is None

    asyncio.run(run())
