"""A split JPEG/metadata arrival must not fabricate a dialog mid-batch."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from test_brain import make
from test_codex_feedback import push, screen

from freefall.brain import updates


@pytest.mark.parametrize(
    "event", ["same", "window", "region", "timeout", "different_frame", "replaced", "hold", "app", "unknown", "stop"]
)
def test_metadata_during_a_batch(monkeypatch, event):
    monkeypatch.setattr(updates, "SETTLE_S", 0)
    brain, planner, backend, _ = make([])
    watcher = updates.TaskUpdates(brain, planner)
    watcher.begin()
    brain._plan_app = "target"
    brain.front_bundle = AsyncMock(return_value="target")
    brain._turn_commands = 2  # one command acknowledged, another still queued
    watcher.dispatched = 1
    layout = dict(meta_received=True, windows=1, region=[10, 20, 320, 200], scale=1)
    base = push(brain, screen(**layout))
    brain._last_dispatch_t = brain.clock.now()
    current = push(brain, screen("blue", client_ts=1))
    waited = asyncio.Event()
    original = brain.ring.wait_metadata

    def deliver():
        if event == "timeout":
            return
        if event == "different_frame":
            push(brain, screen(**layout))
            return
        current.meta.update(layout)
        if event == "window":
            current.meta["windows"] = 2
        elif event == "region":
            current.meta["region"] = [11, 20, 320, 200]
        elif event == "replaced":
            push(brain, screen(**{**layout, "windows": 2}))
        elif event == "hold":
            brain.frame_ready = lambda f: f is not current
        elif event in ("app", "unknown"):
            brain.front_bundle.return_value = "other" if event == "app" else None
        elif event == "stop":
            brain.killswitch.trigger("stop")
        brain.ring.notify()

    async def delayed(frame, reference):
        assert frame is current and reference is base
        asyncio.get_running_loop().call_soon(deliver)
        await original(frame, reference)
        waited.set()

    brain.ring.wait_metadata = delayed

    async def run():
        async with asyncio.timeout(2):
            task = asyncio.create_task(watcher.watch(base))
            if event == "same":
                await waited.wait()
                # The expected input reaction should not stop this batch.
                assert not task.done() and not watcher.replan
                push(brain, screen(**{**layout, "windows": 2}))
            await task
            assert waited.is_set()
            assert not brain.ring._waiters

    asyncio.run(run())
    assert watcher.replan == brain.interrupted.is_set() == (event != "stop")
    assert not backend.posted


def test_local_frame_without_wire_metadata_does_not_wait(monkeypatch):
    monkeypatch.setattr(updates, "SETTLE_S", 0)
    brain, planner, _, _ = make([])
    watcher = updates.TaskUpdates(brain, planner)
    watcher.begin()
    brain._turn_commands = 1
    base = push(brain, screen(windows=1))
    push(brain, screen(windows=2))
    brain.ring.wait_metadata = Mock(side_effect=AssertionError("local capture has no second message"))
    asyncio.run(watcher.watch(base))
    assert watcher.replan
