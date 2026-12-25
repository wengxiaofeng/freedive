"""A delayed visual steer must keep precisely the controls shown to the planner."""

import asyncio

import pytest
from test_brain import make
from test_chatgpt_provider import requests, run_memory, waiting_turn
from test_codex_feedback import begin, echo, push, reply, screen

from freefall.brain import updates
from freefall.elements import ElementStore


@pytest.mark.parametrize(
    "event",
    ["before_echo", "after_echo", "replaced", "layout", "pixels", "generation", "clear", "transient", "lag", "evicted"],
)
def test_steered_element_binding_survives_only_identical_heartbeats(monkeypatch, event):
    monkeypatch.setattr(updates, "SETTLE_S", 0.005)
    brain, _, backend, _ = make([], verify_done=False, max_turns=1)
    brain.elements = ElementStore()

    def show(n):
        f = push(brain, screen(windows=1))
        button = dict(n=n, role="AXButton", title=f"Button {n}", x=10, y=10, w=30, h=25)
        brain.elements.receive(dict(table=f"t{n}", frame_seq=f.seq, frame=[320, 200], elements=[button]))
        return f

    show(1)
    sent = []
    dispatch = brain._dispatch

    async def record(cmd, timing, frame, *args):
        if cmd.verb == "el_press":
            sent.append((frame.seq, cmd.args["table"], cmd.args["el"], brain.table.frame_seq))
            return  # The local executor cannot post a native accessibility action.
        await dispatch(cmd, timing, frame, *args)

    brain._dispatch = record

    async def update(t, msg):
        if event != "before_echo":
            await echo(t, msg)
            while brain._updates.observation is None:
                await asyncio.sleep(0)
        if event == "transient":
            push(brain, screen("black", windows=1))
        if event == "evicted":
            for _ in range(updates.MAX_FRAMES):
                push(brain, screen(windows=1))
        current = push(
            brain,
            screen(
                "blue" if event == "pixels" else "white",
                windows=2 if event == "layout" else 1,
                hold_generation=int(event == "generation"),
            ),
        )
        brain.elements.receive(dict(table="t2", frame_seq=current.seq, frame=[320, 200], unchanged=True))
        if event == "replaced":
            show(2)  # a new full table, even though the client reused its id
        if event == "clear":
            brain.elements.clear()
        if event == "lag":
            push(brain, screen(windows=1))  # no AX report yet for this frame
        if event == "before_echo":
            await echo(t, msg)
        reply(t, 'press #2\ndone "received"')

    async def consume(provider):
        async with asyncio.timeout(2):
            run = await begin(brain, provider)
            shown = show(2)
            return shown.seq, await run

    (seq, result), t = run_memory(waiting_turn, consume, update)
    (steer,) = requests(t, "turn/steer")
    assert "Button 2" in steer["input"][-1]["text"]
    assert not backend.posted
    if event in {"before_echo", "after_echo"}:
        assert sent == [(seq, "t2", 2, seq)]
        assert brain.elements.latest.frame_seq == seq + 1
        assert result.status == "done"
    else:
        assert not sent
