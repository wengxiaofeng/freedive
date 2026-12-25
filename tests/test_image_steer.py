"""A lost in-flight image update discards the turn, not the next fresh observation."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_brain import make
from test_chatgpt_provider import note, requests, run_memory
from test_codex_feedback import push, reply, screen

from freefall.brain import updates


@pytest.mark.parametrize("results", [(False, True), (False, False, None), (False, True, False, True)])
def test_new_turn_can_steer_a_new_image_until_two_consecutive_failures(monkeypatch, results):
    monkeypatch.setattr(updates, "SETTLE_S", 0.005)
    monkeypatch.setattr(updates, "MIN_INTERVAL_S", 0.005)
    brain, _, backend, _ = make([], verify_done=False, max_turns=5)
    push(brain, screen())
    frames = [screen(color) for color in ("blue", "green", "yellow", "black")]

    async def turn(t):
        n = len(requests(t, "turn/start"))
        if n <= len(results):
            push(brain, frames[n - 1])
        else:
            reply(t, 'done "fresh plan"', f"U{n}")

    async def update(t, msg):
        n = len(requests(t, "turn/start"))
        params = msg["params"]
        token = params["expectedTurnId"]
        if not results[n - 1]:
            t.from_codex.put_nowait({"id": msg["id"], "error": {"message": "not accepted"}})
            reply(t, "click 10 20", token)  # raced the unconfirmed update, must never run
            return
        t.from_codex.put_nowait({"id": msg["id"], "result": {"turnId": token}})
        t.from_codex.put_nowait(
            note(
                "item/started",
                threadId=params["threadId"],
                turnId=token,
                item={"type": "userMessage", "clientId": params["clientUserMessageId"]},
            )
        )
        reply(t, 'done "fresh update"' if n == len(results) else "wait 1", token)

    async def consume(provider):
        brain.provider = provider
        async with asyncio.timeout(3):
            return await brain.run("follow the changing display")

    result, t = run_memory(turn, consume, update)
    assert result.summary == ("fresh update" if results[-1] else "fresh plan")
    assert not backend.posted
    sent = requests(t, "turn/steer")
    expected = [frames[i].data_url() for i, ok in enumerate(results) if ok is not None]
    assert [item["url"] for msg in sent for item in msg["input"] if item["type"] == "image"] == expected
    assert result.turns == len(results) + (results[-1] is None)


@pytest.mark.parametrize("reason", ["permission", "budget", "no_images", "correction", "transport"])
def test_only_an_attempted_image_steer_counts_as_a_failure(reason):
    brain, _, _, _ = make([])
    frame = push(brain, screen())
    planner = SimpleNamespace(can_steer=True, steer=AsyncMock(return_value=False))
    watcher = updates.TaskUpdates(brain, planner)
    if reason == "permission":
        brain.frame_ready = lambda f: False
    elif reason == "budget":
        brain.usage.max_bytes = 1
    elif reason == "no_images":
        brain.visual_context = lambda f: ("", [])
    elif reason == "correction":
        frame = None
    else:
        planner.steer.side_effect = TimeoutError
    asyncio.run(watcher._send("update", frame))
    assert watcher.replan
    assert planner.steer.await_count == int(reason in {"correction", "transport"})
    assert watcher.image_failures == int(reason == "transport")
