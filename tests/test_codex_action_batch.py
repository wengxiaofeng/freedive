"""An intermediate action ends its command batch, not necessarily the Codex thread."""

import asyncio

import pytest
from brain_host import as_brain_host
from test_brain import make
from test_chatgpt_provider import MSGS, note, requests, run_memory, tool_request
from test_codex_feedback import echo, push, reply, screen
from test_server import client, until
from test_visual_trigger import WINDOW, watch
from test_visual_review import codex_task, desktop

from freefall.brain import updates
from freefall.providers import chatgpt


@pytest.mark.parametrize("change", ["paint", "correction", "layout", "privacy", "timeout", "refusal", "unsealed"])
def test_repaint_before_input_receipt_discards_the_queue_but_can_drain_a_sealed_batch(monkeypatch, change):
    as_brain_host(monkeypatch, "macos")
    monkeypatch.setattr(updates, "SETTLE_S", 0)
    if change == "timeout":
        monkeypatch.setattr(chatgpt, "ACTION_COMPLETION_GRACE_S", 0.1)
    brain, _, _ = desktop(platform="macos", app_client=True, menu_shortcuts=True, replan_check=True)
    sent, release = asyncio.Event(), asyncio.Event()
    execute = brain.executor.execute
    calls = []

    async def dispatch(cmd, frame):
        calls.append(cmd.verb)
        result = await execute(cmd, frame)
        if cmd.verb == "type":
            brain.executor.waiting_for_input_ack = True
            sent.set()
            await release.wait()
            brain.executor.waiting_for_input_ack = False
            if change == "refusal":
                brain.interrupt("command rejected")
        return result

    brain.executor.execute = dispatch
    newer = screen("blue", windows=2 if change == "layout" else 1, hold_generation=int(change == "privacy"))
    push(brain, screen("white", windows=1))

    async def turn(t):
        if len(requests(t, "turn/start")) > 1:
            reply(t, 'done "checked"', "U2")
            return
        lines = 'type "sample"\npress return'
        if change != "unsealed":
            lines += '\npress cmd+s "Save"'
        t.from_codex.put_nowait(tool_request(lines))
        await sent.wait()
        while brain._turn_commands < (2 if change == "unsealed" else 3):
            await asyncio.sleep(0)
        push(brain, newer)
        await brain.interrupted.wait()
        assert brain._updates.replan
        assert (brain._updates.cancel_drain is not None) == (change in {"paint", "correction", "timeout", "refusal"})
        if change == "correction":
            assert brain.steer("Keep it as a draft")
        if change == "paint":
            late = tool_request("click 10 10")
            late["id"], late["params"]["callId"] = 1001, "late"
            t.from_codex.put_nowait(late)
            t.from_codex.put_nowait(note("turn/completed", turn={"id": "U", "status": "completed"}))
        release.set()

    result, t = codex_task(brain, "Type a phrase and save", turn)
    assert result.summary == "checked"
    assert calls == ["type", "done"]
    turns = requests(t, "turn/start")
    assert [turn["threadId"] for turn in turns] == ["T", "T" if change == "paint" else "T2"]
    assert turns[-1]["input"][-2]["url"] == newer.data_url()
    feedback = turns[-1]["input"][-1]["text"]
    if change == "paint":
        assert "2 queued command(s)" in feedback
        assert 'type "sample" (ok)' in feedback
        assert "press return (ok)" not in feedback and 'press cmd+s "Save" (ok)' not in feedback
        assert not requests(t, "turn/interrupt")
        assert next(m for m in t.sent if m.get("id") == 1001)["result"]["success"] is False
    else:
        assert requests(t, "turn/interrupt") == [{"threadId": "T", "turnId": "U"}]
    if change == "correction":
        assert "Keep it as a draft" in feedback


@pytest.mark.parametrize(
    "action,verb",
    [
        ('press cmd+s "Save"', "press"),
        ('open "Fixture"', "open"),
        (watch(), "watch_until"),
        (watch("notify"), "watch_notify"),
    ],
)
def test_action_awaits_completion_while_dispatching_and_blocks_old_commands(monkeypatch, action, verb):
    as_brain_host(monkeypatch, "macos")
    watching = verb.startswith("watch_")
    brain, _, _, _ = make(
        [], platform="macos", app_client=True, menu_shortcuts=not watching, visual_trigger=watching, verify_done=False
    )
    push(brain, screen())
    newer = screen("blue")
    started = asyncio.Event()
    calls = []
    execute = brain.executor.execute

    async def dispatch(cmd, frame):
        calls.append(cmd.verb)
        started.set()
        return await execute(cmd, frame)

    brain.executor.execute = dispatch

    async def turn(t):
        if len(requests(t, "turn/start")) > 1:
            reply(t, 'done "checked"', "U2")
            return
        t.from_codex.put_nowait(tool_request(action + '\ntype "old"\ndone "premature"'))
        await started.wait()  # the app must not wait for model completion
        push(brain, newer)
        late = tool_request("click 10 10")
        late["id"], late["params"]["callId"] = 1001, "late"
        t.from_codex.put_nowait(late)
        t.from_codex.put_nowait(note("turn/completed", turn={"id": "U", "status": "completed"}))

    async def consume(provider):
        brain.provider = provider
        async with asyncio.timeout(3):
            return await brain.run("Show the next screen")

    result, t = run_memory(turn, consume)
    assert result.summary == "checked" and result.turns == 2
    assert [c for c in calls if c != "done"] == [verb]
    assert next(m for m in t.sent if m.get("id") == 1001)["result"]["success"] is False
    turns = requests(t, "turn/start")
    assert [turn["threadId"] for turn in turns] == ["T", "T"]
    assert turns[-1]["input"][-2]["url"] == newer.data_url()
    assert not requests(t, "turn/interrupt")


@pytest.mark.parametrize("enabled", [True, False])
def test_image_update_preserves_the_clients_watch_capability(monkeypatch, enabled):
    monkeypatch.setattr(updates, "SETTLE_S", 0.005)
    brain, _, _, _ = make([], visual_trigger=enabled, verify_done=False)
    push(brain, screen())
    newer = screen("blue")

    async def turn(t):
        if len(requests(t, "turn/start")) == 1:
            push(brain, newer)
        else:
            reply(t, 'done "checked"', "U2")

    async def update(t, msg):
        await echo(t, msg)
        reply(t, watch("notify"))

    async def consume(provider):
        brain.provider = provider
        async with asyncio.timeout(3):
            return await brain.run("Notify me when the color appears")

    result, t = run_memory(turn, consume, update)
    assert len(requests(t, "turn/steer")) == 1
    assert result.summary == "checked"
    expected = [watch("notify")] if enabled else []
    assert [a.command for a in result.timings] == [*expected, 'done "checked"']


def test_correction_revokes_a_client_watch_after_codex_completes(monkeypatch):
    as_brain_host(monkeypatch, "macos")

    async def turn(t):
        reply(t, watch())

    async def consume(provider):
        async with asyncio.timeout(4), client("background", **WINDOW) as (ws, s):
            brain = s.brain(planning=True, model=provider)
            task = asyncio.create_task(brain.run("Pause when the color appears"))
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            while brain.provider._active is not None:
                await asyncio.sleep(0)
            assert brain.provider._thread is not None and cmd["cmd_id"] in s.pending
            assert brain.steer("Leave playback alone")
            await until(ws, "watch.cancel", cmd_id=cmd["cmd_id"])
            result = await task
            assert result.status == "stopped" and not s.acted and not s.pending

    _, t = run_memory(turn, consume)
    assert len(requests(t, "turn/start")) == 1
    assert not requests(t, "turn/steer")


def test_missing_action_completion_retires_thread_and_allows_new_plan(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    monkeypatch.setattr(chatgpt, "ACTION_COMPLETION_GRACE_S", 0.03)
    brain, _, _, _ = make([], platform="macos", app_client=True, menu_shortcuts=True, verify_done=False)
    push(brain, screen())

    async def turn(t):
        if len(requests(t, "turn/start")) == 1:
            t.from_codex.put_nowait(tool_request('press cmd+s "Save"'))
            t.from_codex.put_nowait(note("turn/completed", turn={"id": "other", "status": "completed"}))
        else:
            reply(t, 'done "checked"', "U2")

    async def consume(provider):
        brain.provider = provider
        async with asyncio.timeout(1):
            return await brain.run("Show the next screen")

    result, t = run_memory(turn, consume)
    assert result.summary == "checked"
    assert [turn["threadId"] for turn in requests(t, "turn/start")] == ["T", "T2"]
    assert requests(t, "turn/interrupt") == [{"threadId": "T", "turnId": "U"}]


@pytest.mark.parametrize("late_turn", ["U", "older"])
@pytest.mark.parametrize("hard_timeout", [False, True])
def test_stalled_refusal_cannot_extend_the_action_deadline(monkeypatch, late_turn, hard_timeout):
    monkeypatch.setattr(chatgpt, "ACTION_COMPLETION_GRACE_S", 2 if hard_timeout else 0.05)
    stalled = asyncio.Event()

    async def turn(t):
        send = t.send

        async def block_late_reply(msg):
            if msg.get("id") == 1001:
                stalled.set()
                await asyncio.Event().wait()
            await send(msg)

        t.send = block_late_reply
        t.from_codex.put_nowait(tool_request('open "Fixture"'))
        late = tool_request("click 10 10", turnId=late_turn)
        late["id"], late["params"]["callId"] = 1001, "late"
        t.from_codex.put_nowait(late)
        t.from_codex.put_nowait(note("turn/completed", turn={"id": "U", "status": "completed"}))

    async def consume(provider):
        planner = provider.for_task()
        planner.turn_timeout_s = 0.05 if hard_timeout else 2
        stream = planner.stream(MSGS)
        async with asyncio.timeout(1):
            assert (await anext(stream)).strip() == 'open "Fixture"'
            planner.close_action_batch()
            with pytest.raises(chatgpt.ProviderError if hard_timeout else StopAsyncIteration):
                await anext(stream)
            assert stalled.is_set() and planner._thread is None
            await planner.aclose()

    _, t = run_memory(turn, consume)
    assert requests(t, "turn/interrupt") == [{"threadId": "T", "turnId": "U"}]


@pytest.mark.parametrize("operation", ["deadline", "cancel", "done"])
def test_action_grace_preserves_timeout_cancel_and_immediate_done(operation):
    async def turn(t):
        t.from_codex.put_nowait(tool_request('done "ok"' if operation == "done" else 'open "Fixture"'))

    async def consume(provider):
        planner = provider.for_task()
        if operation == "deadline":
            planner.turn_timeout_s = 0.05
        stream = planner.stream(MSGS)
        async with asyncio.timeout(1):
            await anext(stream)
            if operation == "done":
                planner.finish_commands()
                with pytest.raises(StopAsyncIteration):
                    await anext(stream)
            else:
                planner.close_action_batch()
                if operation == "deadline":
                    with pytest.raises(chatgpt.ProviderError, match="turn took longer"):
                        await anext(stream)
                else:
                    reading = asyncio.create_task(anext(stream))
                    await asyncio.sleep(0)
                    reading.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await reading
            await planner.aclose()

    _, t = run_memory(turn, consume)
    assert requests(t, "turn/interrupt") == [{"threadId": "T", "turnId": "U"}]
