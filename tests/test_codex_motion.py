"""Dynamic image updates with a scripted app-server, no native input."""

import asyncio

import pytest
from test_brain import make
from test_chatgpt_provider import note, requests, run_memory, tool_request, waiting_turn
from test_codex_feedback import begin, echo, push, reply, screen

from freefall.brain import updates
from freefall.elements import ElementStore


@pytest.mark.parametrize("change", ["motion", "after_wait", "queued", "layout", "privacy", "app"])
def test_only_a_final_wait_can_span_motion_on_the_same_view(monkeypatch, change):
    monkeypatch.setattr(updates, "SETTLE_S", 0.005)
    b, _, backend, _ = make([], verify_done=False)
    push(b, screen())
    started, release = asyncio.Event(), asyncio.Event()
    execute = b.executor.execute
    app = "movie"

    async def front():
        return app

    async def delay(cmd, frame):
        if cmd.verb == "wait":
            started.set()
            await release.wait()
        return await execute(cmd, frame)

    b.front_bundle = front
    b.executor.execute = delay

    async def turn(t):
        nonlocal app
        if len(requests(t, "turn/start")) > 1:
            reply(t, 'done "current"', "U2")
            return
        line = "wait 1" + ("\nclick 50 50" if change == "queued" else "")
        t.from_codex.put_nowait(tool_request(line))
        await started.wait()
        if change == "queued":
            while b._turn_commands != 2:
                await asyncio.sleep(0)
        if change == "after_wait":
            release.set()
            while not b._updates.dispatched:
                await asyncio.sleep(0)
        if change == "app":
            app = "different"
        push(
            b,
            screen("blue", (640, 400) if change == "layout" else (320, 200), hold_generation=int(change == "privacy")),
        )
        session = b._updates
        while not (session.batch_closed or session.replan):
            await asyncio.sleep(0.001)
        if session.batch_closed:
            # A second tool call on the old view must be declined, even if
            # the wait has not finished and the model sends a fresh call ID.
            late = tool_request("click 10 10")
            late["id"], late["params"]["callId"] = 1001, "late"
            t.from_codex.put_nowait(late)
            t.from_codex.put_nowait(note("turn/completed", turn={"id": "U", "status": "completed"}))
        release.set()

    async def consume(p):
        b.provider = p
        async with asyncio.timeout(3):
            return await b.run("watch the movie")

    result, t = run_memory(turn, consume)
    assert result.summary == "current" and result.turns == 2
    assert not backend.posted and not requests(t, "turn/steer")
    feedback = requests(t, "turn/start")[-1]["input"][-1]["text"]
    assert ("1 queued command(s) after wait did not run" in feedback) == (change == "queued")
    if change in {"motion", "after_wait"}:
        assert [x["threadId"] for x in requests(t, "turn/start")] == ["T", "T"]
        assert not requests(t, "turn/interrupt")
        answer = next(m for m in t.sent if m.get("id") == 1001)
        assert answer["result"]["success"] is False
        assert "No more commands" in answer["result"]["contentItems"][0]["text"]
    else:
        assert requests(t, "turn/interrupt") == [{"threadId": "T", "turnId": "U"}]
        assert [x["threadId"] for x in requests(t, "turn/start")] == ["T", "T2"]


def test_repeated_timecode_updates_keep_the_turn_but_a_changed_control_is_forwarded(monkeypatch):
    monkeypatch.setattr(updates, "SETTLE_S", 0.005)
    monkeypatch.setattr(updates, "MIN_INTERVAL_S", 0.005)
    b, _, backend, _ = make([], verify_done=False)
    b.elements = ElementStore()

    def show(seconds, label="Pause"):
        f = push(b, screen(changed_rect=[10, 10, 80, 40]))
        controls = [
            dict(n=1, role="AXStaticText", value=f"00:{seconds:02}", x=10, y=10, w=80, h=40),
            dict(n=2, role="AXButton", title=label, x=120, y=10, w=80, h=40),
        ]
        b.elements.receive(dict(table=f"t{seconds}", frame_seq=f.seq, frame=[320, 200], elements=controls))

    show(0)

    async def update(t, msg):
        await echo(t, msg)
        if len(requests(t, "turn/steer")) == 2:
            reply(t, 'done "updated"')

    async def consume(p):
        async with asyncio.timeout(3):
            run = await begin(b, p)
            show(1)
            while b._updates.observation is None and not run.done():
                await asyncio.sleep(0.001)
            for i in range(2, 5):
                show(i)
                while b.replans_skipped < i - 1 and not run.done():
                    await asyncio.sleep(0.001)
            show(5, "Play")
            return await run

    result, t = run_memory(waiting_turn, consume, update)
    assert result.summary == "updated" and not backend.posted
    assert b.replans_skipped == 3 and len(requests(t, "thread/start")) == 1
    first, last = requests(t, "turn/steer")
    assert "00:01" in first["input"][-1]["text"]
    assert "00:05" in last["input"][-1]["text"] and "Play" in last["input"][-1]["text"]


def test_continuous_playback_during_waits_does_not_rebuild_the_thread(monkeypatch):
    monkeypatch.setattr(updates, "SETTLE_S", 0.005)
    b, _, backend, _ = make([], verify_done=False, max_turns=6)
    colors = ["white", "green", "red", "blue", "black", "grey"]
    frames = [screen(color) for color in colors]
    push(b, frames[0])

    async def turn(t):
        i = len(requests(t, "turn/start"))
        token = f"U{i}" if i > 1 else "U"
        if i == len(frames):
            reply(t, 'done "observed"', token)
            return
        t.from_codex.put_nowait(tool_request("wait 1", turnId=token))
        while not b._updates.waiting:
            await asyncio.sleep(0.001)
        push(b, frames[i])
        while not b._updates.batch_closed:
            await asyncio.sleep(0.001)
        t.from_codex.put_nowait(note("turn/completed", turn={"id": token, "status": "completed"}))

    async def consume(p):
        b.provider = p
        async with asyncio.timeout(3):
            return await b.run("Observe the changing display")

    result, t = run_memory(turn, consume)
    assert result.status == "done" and result.turns == len(frames)
    assert not backend.posted and not requests(t, "turn/interrupt") and not requests(t, "turn/steer")
    assert len(requests(t, "thread/start")) == len(requests(t, "thread/unsubscribe")) == 1
    for turn, frame in zip(requests(t, "turn/start"), frames, strict=True):
        assert turn["threadId"] == "T" and turn["input"][-2]["url"] == frame.data_url()
