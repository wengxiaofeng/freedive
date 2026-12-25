"""An intermediate action ends its command batch, not necessarily the Codex thread."""

import asyncio

import pytest
from brain_host import as_brain_host
from test_brain import make
from test_chatgpt_provider import MSGS, note, requests, run_memory, tool_request
from test_codex_feedback import push, reply, screen

from freefall.providers import chatgpt


@pytest.mark.parametrize("action", ['press cmd+s "Save"', 'open "Fixture"'])
def test_action_awaits_completion_while_dispatching_and_blocks_old_commands(monkeypatch, action):
    as_brain_host(monkeypatch, "macos")
    brain, _, _, _ = make([], platform="macos", app_client=True, menu_shortcuts=True, verify_done=False)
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
    assert [c for c in calls if c != "done"] == [action.split()[0]]
    assert next(m for m in t.sent if m.get("id") == 1001)["result"]["success"] is False
    turns = requests(t, "turn/start")
    assert [turn["threadId"] for turn in turns] == ["T", "T"]
    assert turns[-1]["input"][-2]["url"] == newer.data_url()
    assert not requests(t, "turn/interrupt")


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
