"""Local regressions for repeated waits and spoken corrections on static screens."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from test_brain import make
from test_chatgpt_provider import requests, run_memory
from test_codex_feedback import begin, echo, push, reply, screen

from freefall.elements import ElementStore


def test_wait_and_done_only_turns_dont_settle_the_same_click_again():
    b, planner, _, _ = make(
        ["click 10 20\n", "wait 1\n", 'click 40 50\ndone "clicked"\n', 'done "already open"\n'],
        dry_run=False,
        max_turns=4,
        early_done_threshold=None,
        verify_done=True,
    )
    b._watch_app_response = AsyncMock()  # only count the blocking settle checks
    b.ring.wait_change_after = AsyncMock(return_value=None)
    b._verify_done = AsyncMock(return_value=0.99)
    result = asyncio.run(b.run("open the menu"))
    assert result.status == "done" and result.summary == "already open"
    assert b.ring.wait_change_after.await_count == 2
    assert b._last_dispatch_t == result.timings[2].dispatched_t
    assert "No visible screen change after click 10 20" in planner.calls[1]["messages"][1].content
    assert "No visible screen change after click 40 50" in planner.calls[3]["messages"][1].content
    b._verify_done.assert_awaited_once()


@pytest.mark.parametrize(
    "change",
    ["heartbeat", "same_ax", "new_ax", "missing_ax", "layout", "privacy", "transient", "app"],
)
def test_spoken_correction_only_keeps_the_turn_for_unchanged_views(change):
    b, _, backend, _ = make([], verify_done=False)
    first = push(b, screen())
    if change.endswith("_ax"):
        b.elements = ElementStore()
        b.elements.receive(dict(table="A", frame_seq=first.seq, frame=[320, 200], elements=[]))

    async def turn(t):
        if len(requests(t, "turn/start")) == 2:
            reply(t, 'done "replanned"', "U2")

    async def update(t, msg):
        await echo(t, msg)
        reply(t, 'done "steered"')

    async def consume(provider):
        async with asyncio.timeout(3):
            run = await begin(b, provider)
            release = b.pause_for_speech()
            if change == "transient":
                push(b, screen("blue"))
            if change == "app":
                b.front_bundle = AsyncMock(return_value="other")
            meta = {"layout": {"windows": 2}, "privacy": {"hold_generation": 1}}.get(change, {})
            current = push(b, screen(**meta))
            if change == "same_ax":
                b.elements.receive(dict(table="A", frame_seq=current.seq, frame=[320, 200], unchanged=True))
            if change == "new_ax":
                b.elements.receive(dict(table="B", frame_seq=current.seq, frame=[320, 200], elements=[]))
            assert b.steer("last week instead")
            release()
            return await run

    result, t = run_memory(turn, consume, update)
    assert not backend.posted
    if change in {"heartbeat", "same_ax"}:
        assert result.summary == "steered" and result.turns == 1
        (steer,) = requests(t, "turn/steer")
        assert len(steer["input"]) == 1 and "last week instead" in steer["input"][0]["text"]
    else:
        assert result.summary == "replanned" and result.turns == 2
        assert not requests(t, "turn/steer")
        assert "last week instead" in requests(t, "turn/start")[-1]["input"][-1]["text"]
