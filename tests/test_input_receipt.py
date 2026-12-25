"""An action can change the window while the transport still owes its receipt."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from test_brain import make
from test_codex_feedback import push, screen
from test_server import ack, client, until

from freefall.brain import updates
from freefall.providers.fake import FakeProvider


@pytest.mark.parametrize("case", ["sent", "sending", "queued", "app", "privacy", "wait", "no_proof"])
@pytest.mark.parametrize("prior", [0, 1])
def test_only_the_last_transmitted_mutation_may_finish_on_a_window_change(monkeypatch, case, prior):
    monkeypatch.setattr(updates, "SETTLE_S", 0)
    b, _, backend, _ = make([])
    planner = Mock()
    w = updates.TaskUpdates(b, planner)
    w.begin()
    b._plan_app = "target"
    b.front_bundle = AsyncMock(return_value="other" if case == "app" else "target")
    b._planner_checks_goal = lambda: case != "no_proof"
    b._turn_commands = prior + (2 if case == "queued" else 1)
    b._turn_mutated = bool(prior)
    b.executor.waiting_for_input_ack = case != "sending"
    w.dispatched = prior
    w.waiting = prior + 1 if case == "wait" else 0
    base = push(b, screen(windows=1))
    push(b, screen(windows=2, hold_generation=int(case == "privacy")))
    asyncio.run(asyncio.wait_for(w.watch(base), 2))
    assert not backend.posted
    assert w.replan == b.interrupted.is_set() == (case != "sent")
    assert planner.close_batch.called == w.batch_closed == (case == "sent")
    assert b._turn_mutated == bool(prior)


@pytest.mark.parametrize("ok", [True, False])
def test_waiting_for_input_ack_only_after_transport_and_until_receipt(ok):
    async def run():
        async with client("background", target_app="FixtureApp") as (ws, s):
            b = s.brain(planning=True, model=FakeProvider(script=["click 10 10\n"]))
            b.cfg.max_turns = 1
            b.cfg.verify_done = False
            b.cfg.app_response_timeout_s = 0.01
            original = s.emit

            async def emit(kind, **data):
                if kind == "computer.commands":
                    assert not b.executor.waiting_for_input_ack
                await original(kind, **data)

            s.emit = emit
            task = asyncio.create_task(b.run("select an item"))
            command = (await until(ws, "computer.commands"))["cmds"][0]
            assert b.executor.waiting_for_input_ack
            await ack(ws, command, ok=ok)
            if not ok:
                from test_server import frame, send

                await ws.send(frame(18, "black"))
                await send(ws, "media.frame.meta", seq=18, display=7)
            await asyncio.wait_for(task, 3)
            assert s.awaiting_receipt is None and not b.executor.waiting_for_input_ack

    asyncio.run(asyncio.wait_for(run(), 5))
