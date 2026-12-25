"""Temporal grounding with synthetic screens only. No disk archive or desktop input."""

import asyncio
from io import BytesIO

import pytest
from PIL import Image

from freefall.brain import updates, vision
from freefall.commands import LineParser, parse_line
from freefall.types import Frame
from test_brain import make
from test_chatgpt_provider import requests, run_memory, waiting_turn
from test_codex_feedback import begin, echo, push, reply, screen


def test_transition_frames_are_reduced_latest_is_original_and_only_new_changes_repeat():
    brain, provider, _, _ = make([], verify_done=False)
    initial = push(brain, screen("white", (960, 640)))
    seen = []

    async def stream(messages, *, images, **kwargs):
        seen.append((messages[-1].content, list(images)))
        if len(seen) == 1:
            for color in ("red", "green", "blue"):
                push(brain, screen(color, (960, 640)))
            yield "wait 1\n"
        elif len(seen) == 2:
            yield "wait 1\n"
        else:
            yield 'done "finished"\n'

    provider.stream = stream
    assert asyncio.run(brain.run("compare the status changes")).status == "done"
    assert seen[0][1] == [initial]  # never include a previous task
    text, images = seen[1]
    assert [f.seq for f in images] == [3, 4, 5]
    assert "Only image 3 is current" in text and "recall SEQ" in text
    for frame in images[:-1]:
        with Image.open(BytesIO(frame.jpeg)) as preview:
            assert preview.width == frame.width == 640 and preview.height == frame.height
    assert images[-1] is brain.ring.newest()
    assert seen[2][1] == [images[-1]]
    assert not brain._vision.frames and not brain._vision.actions


def test_recall_is_read_only_and_drops_following_actions_and_old_commands():
    brain, provider, backend, _ = make([], verify_done=False)
    prior = push(brain, screen("red"))
    seen = []

    async def stream(messages, *, images, **kwargs):
        seen.append((messages[-1].content, [f.seq for f in images]))
        if len(seen) == 1:
            push(brain, screen("blue"))
            yield "wait 1\n"
        elif len(seen) == 2:
            yield f'recall {prior.seq}\nclick 10 10\ndone "wrong"\n'
        else:
            yield 'done "read back"\n'

    provider.stream = stream
    result = asyncio.run(brain.run("what changed?"))
    assert result.summary == "read back" and not backend.posted
    assert seen[1][1] == [3] and seen[2][1] == [2, 3]
    assert "Only image 2 is current" in seen[2][0]
    assert parse_line("recall 2") is None  # no direct command, MCP or live tool
    assert LineParser().feed("recall 2\n") == []
    assert LineParser(allow_recall=True).feed("<think>recall 2</think>\n") == []


def test_recorder_keeps_transient_evidence_even_after_the_capture_ring_wraps():
    brain, provider, _, _ = make([], verify_done=False)
    base = push(brain, screen("red"))
    seen = []

    async def stream(messages, *, images, **kwargs):
        seen.append([f.seq for f in images])
        if len(seen) == 1:
            # A brief notification followed by many identical heartbeats.
            flash = push(brain, screen("blue"))
            while brain._vision.seen < flash.seq:
                await asyncio.sleep(0)
            for _ in range(10):
                push(brain, screen("green"))
            assert flash not in brain.ring.latest(20)
            yield "wait 1\n"
        else:
            yield 'done "read flash"\n'

    async def run():
        async with asyncio.timeout(3):
            return await brain.run("check for a notification")

    provider.stream = stream
    assert asyncio.run(run()).status == "done"
    assert seen == [[base.seq], [base.seq + 1, brain.ring.newest().seq]]


@pytest.mark.parametrize("length", [14, 35], ids=["sampling", "eviction-and-sampling"])
def test_one_frame_change_survives_near_duplicate_noise(length):
    brain, _, _, _ = make([])
    v = brain._vision
    initial = push(brain, screen("white"))
    v.add(initial)
    v.presented(initial)
    for seq in range(initial.seq + 1, initial.seq + length):
        color = "purple" if seq == 7 else ("white" if seq % 2 == 0 else "whitesmoke")
        v.add(push(brain, screen(color)))
    latest = brain.ring.newest()
    _, images = brain.visual_context(latest)
    assert [f.seq for f in images] == [7, latest.seq]
    assert images[-1] is latest and len(v.frames) <= vision.MAX_FRAMES
    assert v._quiet <= {f.seq for f in v.frames}
    v.clear()
    assert not v._quiet


@pytest.mark.parametrize("length", [10, 38], ids=["sampling", "eviction-and-sampling"])
def test_distinct_flash_wins_over_recurring_large_changes(length):
    brain, _, _, _ = make([])
    v = brain._vision
    initial = push(brain, screen("black"))
    v.add(initial)
    v.presented(initial)
    for i in range(length):
        color = "#505050" if i % 2 == 0 else "#909090"
        if i == 1:
            color = "red"
        v.add(push(brain, screen(color)))
    latest = push(brain, screen("white"))
    _, images = brain.visual_context(latest)
    seqs = [f.seq for f in images]
    assert initial.seq + 2 in seqs and seqs == sorted(seqs)
    assert images[-1] is latest and len(images) <= vision.MAX_HISTORY_IMAGES + 1
    # The same view can continue to arrive with new sequence numbers.
    # These frames should never leave per-sequence cache entries behind.
    for _ in range(5):
        brain.visual_context(push(brain, screen("white")))
    retained = {f.seq for f in v.frames}
    assert len(retained) <= vision.MAX_FRAMES
    assert v._colors.keys() <= retained
    assert all(a in retained and b in retained for a, b in v._distances)
    v.clear()
    assert not v._colors and not v._distances


def test_repeated_blink_reuses_classification_but_new_window_still_matters(monkeypatch):
    brain, _, _, _ = make([])
    v = brain._vision
    first = push(brain, screen("white", windows=1))
    v.add(first)
    v.presented(first)
    comparisons = []
    original = vision.significant_change

    def compare(a, b, *args, **kwargs):
        comparisons.append((a.seq, b.seq))
        return original(a, b, *args, **kwargs)

    monkeypatch.setattr(vision, "significant_change", compare)
    for i in range(32):
        v.add(push(brain, screen("whitesmoke" if i % 2 == 0 else "white", windows=2 if i == 6 else 1)))
    latest = brain.ring.newest()
    assert [f.seq for f in brain.visual_context(latest)[1]] == [first.seq + 7, latest.seq]
    assert len(comparisons) < 10


def test_slow_drift_and_explicit_recall_survive_noise_filtering():
    brain, _, _, _ = make([])
    v = brain._vision
    first = push(brain, screen("white"))
    v.add(first)
    v.presented(first)
    # Adjacent samples stay below the change threshold. A long fade does not.
    for level in range(250, 209, -5):
        v.add(push(brain, screen((level,) * 3)))
    latest = push(brain, screen("white"))
    v.add(latest)
    assert len(brain.visual_context(latest)[1]) >= 2
    v.requested = first.seq + 1
    _, images = brain.visual_context(latest, recall=True)
    assert first.seq + 1 in {f.seq for f in images}
    assert len(images) <= vision.MAX_HISTORY_IMAGES + 1


def test_reference_and_review_share_bounded_frames_and_safe_action_names(monkeypatch):
    brain, _, _, _ = make([])
    v = brain._vision
    first = push(brain, screen("red"))
    v.add(first)
    brain.remember_reference(first)
    v.mark(first, "type")
    for _ in range(14):
        for color in ("blue", "green"):
            v.add(push(brain, screen(color)))
    assert len(v.frames) == vision.MAX_FRAMES and v.frames[0] is first
    latest = brain.ring.newest()
    text, images = brain.visual_context(latest)
    assert "Speech began at seq 2" in text and "before type" in text
    assert images[0].seq == first.seq and images[-1] is latest
    assert len(images) <= vision.MAX_HISTORY_IMAGES + 1
    v.presented(latest)
    assert brain.visual_context(latest)[1] == [latest]
    summary, review = brain.visual_context(latest, recall=True)
    assert "before type" in summary and "recall SEQ" not in summary
    assert 1 < len(review) <= 5 and review[-1] is latest
    # Bytes, independent of count, bound even a pinned speech reference.
    monkeypatch.setattr(vision, "MAX_BYTES", len(latest.jpeg) + 100)
    v.add(push(brain, screen("black")))
    assert sum(len(f.jpeg) for f in v.frames) <= vision.MAX_BYTES


def test_history_cannot_cross_a_privacy_hold_or_disclose_masked_generation():
    brain, _, _, _ = make([])
    current = 0
    brain.frame_ready = lambda f: f.meta.get("hold_generation") == current
    old = push(brain, screen("red", hold_generation=0))
    brain.remember_reference(old)
    brain._vision.mark(old, "type")
    current = 1
    withheld = push(brain, screen("yellow", hold_generation=-1))
    assert brain.visual_context(withheld, recall=True) == ("", [])
    new = push(brain, screen("green", hold_generation=1))
    brain._vision.requested = old.seq
    text, images = brain.visual_context(new)
    assert images == [new] and "before type" not in text and "Speech began" not in text
    brain.cfg.frames_per_turn = 4
    assert brain.visual_context(new)[1] == [new]
    brain.frames_held = lambda: ("mask pending", 0)
    assert brain.visual_context(new) == ("", [])
    assert not brain._vision.frames
    assert not brain._vision._colors and not brain._vision._distances


def test_capture_noise_and_undecodable_past_frames_stay_off_the_wire():
    brain, _, _, _ = make([])
    v = brain._vision
    first = push(brain, screen("blue"))
    v.add(first)
    v.presented(first)
    v.add(push(brain, Frame(b"broken", 320, 200, 0)))
    v.add(push(brain, screen("#fafafa")))
    last = push(brain, screen("white"))
    assert brain.visual_context(last)[1] == [last]


@pytest.mark.parametrize("final_color", ["green", "white"], ids=["changed", "flash-and-restore"])
def test_codex_steer_sends_a_bounded_transition_and_the_latest_original(monkeypatch, final_color):
    monkeypatch.setattr(updates, "SETTLE_S", 0.01)
    b, _, _, _ = make([], verify_done=False)
    push(b, screen("white"))
    latest = screen(final_color)

    async def update(t, msg):
        await echo(t, msg)
        reply(t, 'done "done"')

    async def consume(provider):
        async with asyncio.timeout(3):
            run = await begin(b, provider)
            push(b, screen("blue", windows=2))
            push(b, latest)
            return await run

    result, transport = run_memory(waiting_turn, consume, update)
    assert result.status == "done"
    (steer,) = requests(transport, "turn/steer")
    assert [item["type"] for item in steer["input"]] == ["image", "image", "text"]
    assert steer["input"][1]["url"] == latest.data_url()
    assert "Only image 2 is current" in steer["input"][-1]["text"]


def test_old_inspect_zoom_cannot_cross_a_hold_generation():
    brain, provider, _, _ = make([], verify_done=False, frames_per_turn=3)
    push(brain, screen("red", hold_generation=0))
    generation = 0
    brain.frame_ready = lambda f: f.meta.get("hold_generation") == generation
    seen = []

    async def stream(messages, *, images, **kwargs):
        nonlocal generation
        seen.append(list(images))
        if len(seen) == 1:
            yield "inspect 0 0 100 100\n"
            while not brain.extra_images:
                await asyncio.sleep(0)
            generation += 1
            push(brain, screen("green", hold_generation=generation))
        else:
            yield 'done "read"\n'

    async def run():
        async with asyncio.timeout(2):
            return await brain.run("inspect the document")

    provider.stream = stream
    assert asyncio.run(run()).status == "done"
    assert seen[1] == [brain.ring.newest()]


def test_speech_during_motion_defers_visual_steer_until_the_correction(monkeypatch):
    monkeypatch.setattr(updates, "SETTLE_S", 0.01)
    b, _, backend, _ = make([], verify_done=False)
    push(b, screen("blue"))
    latest = screen("green")

    async def turn(t):
        if len(requests(t, "turn/start")) == 2:
            reply(t, 'done "new"', "U2")

    async def consume(provider):
        async with asyncio.timeout(3):
            run = await begin(b, provider)
            release = b.pause_for_speech()
            push(b, latest)
            await asyncio.sleep(0.04)
            assert b.steer("the one on the left when I spoke")
            release()
            return await run

    result, transport = run_memory(turn, consume)
    assert result.summary == "new" and not backend.posted
    assert not requests(transport, "turn/steer")
    turn_input = requests(transport, "turn/start")[-1]["input"]
    assert turn_input[-2]["url"] == latest.data_url()
    assert "Speech began at seq 2" in turn_input[-1]["text"]


def test_cancellation_drops_all_screens():
    b, provider, _, _ = make([])
    started = asyncio.Event()

    async def stream(*args, **kwargs):
        started.set()
        await asyncio.Future()
        yield "never"

    async def run():
        provider.stream = stream
        work = asyncio.create_task(b.run("wait"))
        await started.wait()
        assert b._vision.frames
        work.cancel()
        await asyncio.gather(work, return_exceptions=True)
        assert not b._vision.frames and not b.ring._waiters

    asyncio.run(run())
