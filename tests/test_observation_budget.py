"""Real JPEGs, task-scoped model budgets and bounded working state. No network or OS input."""

import asyncio
import json
from io import BytesIO
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image
from test_brain import make
from test_codex_feedback import push, screen
from test_screen_watch import MATCH, WAIT
from test_visual_review import desktop

from freefall.brain import observation
from freefall.brain.work import Progress
from freefall.capture.gate import ChangeGate, encode_jpeg
from freefall.capture.keyframes import evidence_changed
from freefall.config import ConfigError, load_config
from freefall.decide.local import LocalDecider
from freefall.types import Frame


def indicator(color, n=16, *, outside="white", size=(1920, 1080)):
    im = Image.new("RGB", size, outside)
    im.paste(color, (480, 240, 480 + n, 240 + n))
    return Frame(encode_jpeg(im), *size, 0)


@pytest.mark.parametrize("n", [16, 24, 32, 48])
def test_small_equal_luminance_status_badge_survives_capture_and_change_detection(n):
    red, green = indicator("red", n), indicator("green", n)
    gate = ChangeGate(color=True)
    for time, f in enumerate((red, green)):
        with Image.open(BytesIO(f.jpeg)) as im:
            assert gate.check(im, time / 10)[:2] == (True, True)
    assert evidence_changed(red, green, 0.003)


def test_caret_noise_does_not_trigger_a_watch():
    im = Image.new("RGB", (1920, 1080), "white")
    im.paste("black", (480, 240, 482, 270))
    assert not evidence_changed(screen(size=im.size), Frame(encode_jpeg(im), *im.size, 0), 0.003)


def test_only_the_region_is_sent_and_a_flash_is_seen_between_checks(monkeypatch):
    monkeypatch.setattr(observation, "MIN_INTERVAL", 0.001)
    b, p, backend, _ = make([], dry_run=False, max_seconds=2)
    push(b, indicator("red"))
    sent = []

    async def read(messages, images, schema):
        (image,) = images
        assert json.loads(messages[1].content) == {"condition": "灯变绿"}
        assert image.width == image.height == 16 and image.label == "watch region"
        with Image.open(BytesIO(image.jpeg)) as im:
            assert im.size == (16, 16)
            sent.append(im.getpixel((8, 8)))
        if len(sent) == 1:
            push(b, indicator("red", outside="black"))
            push(b, indicator("green"))
            push(b, indicator("red"))
            return WAIT
        return MATCH

    p.read_screen = read
    task = "/观察 [480,240,16,16] 灯变绿 => 打开报告"
    assert observation.watch_followup(task) == "打开报告"
    assert observation.watch_followup("请解释 =>") is None
    result = asyncio.run(b.run(task))
    assert result.status == "done" and result.turns == 2
    assert sent[0][0] > sent[0][1] and sent[1][1] > sent[1][0]
    assert result.usage["by_stage"] == {"watch": 2}
    assert not backend.posted


@pytest.mark.parametrize("area", ["[1,2,3]", "[0,0,0,3]", "[310,10,20,20]", "[-1,0,4,4]"])
def test_an_invalid_area_never_falls_back_to_sending_the_desktop(area):
    b, p, backend, _ = make([MATCH])
    push(b, screen())
    assert asyncio.run(b.run(f"/watch {area} ready")).status == "error"
    assert not p.calls and not backend.posted


@pytest.mark.parametrize("verdict", [WAIT, MATCH])
def test_display_change_stops_a_region_watch(monkeypatch, verdict):
    monkeypatch.setattr(observation, "MIN_INTERVAL", 0.001)
    b, p, _, _ = make([], max_seconds=1)
    push(b, screen(display=1))

    async def read(*args):
        push(b, screen(display=2))
        return verdict

    p.read_screen = AsyncMock(side_effect=read)
    result = asyncio.run(b.run("/watch [0,0,50,50] green"))
    assert result.status == "error" and "moved" in result.error
    p.read_screen.assert_awaited_once()


@pytest.mark.parametrize("first_verdict", [WAIT, MATCH])
@pytest.mark.parametrize("change", ["same", "moved", "missing"])
def test_region_watch_waits_for_its_own_mapping_before_crop_and_before_done(monkeypatch, first_verdict, change):
    monkeypatch.setattr(observation, "MIN_INTERVAL", 0.001)
    b, p, _, _ = make([], max_seconds=1)
    origin = push(b, screen("red", display=7, client_ts=1.0, scale=2, meta_received=True))

    async def read(*args):
        if p.read_screen.await_count > 1:
            return MATCH
        # The socket reader publishes the JPEG before the frame metadata.
        later = push(b, screen("green", display=7, client_ts=2.0))

        def meta():
            later.meta.update(scale=1 if change == "moved" else 2, meta_received=True)
            b.ring.notify()

        if change != "missing":
            asyncio.get_running_loop().call_later(0.01, meta)
        return first_verdict

    p.read_screen = AsyncMock(side_effect=read)
    result = asyncio.run(b.run("/watch [0,0,64,64] ready"))
    assert origin.meta["scale"] == 2
    assert result.status == ("done" if change == "same" else "error")
    assert p.read_screen.await_count == (2 if change == "same" and first_verdict == WAIT else 1)


def test_region_watch_waits_for_initial_metadata_and_freezes_the_mapping():
    b, p, _, _ = make([], max_seconds=1)
    origin = push(b, screen("red", display=7, client_ts=1.0))

    async def read(*args):
        assert origin.meta.get("scale") == 2
        origin.meta["scale"] = 1
        push(b, screen("green", display=7, client_ts=2.0, scale=1, meta_received=True))
        return MATCH

    async def run():
        def meta():
            origin.meta.update(scale=2, meta_received=True)
            b.ring.notify()

        asyncio.get_running_loop().call_later(0.01, meta)
        p.read_screen = read
        return await b.run("/watch [0,0,64,64] ready")

    result = asyncio.run(run())
    assert result.status == "error" and "moved" in result.error


@pytest.mark.parametrize(("color", "status"), [("green", "done"), ("red", "unverified")])
def test_a_badge_change_while_the_planner_answers_invalidates_done(color, status):
    b, p, backend, _ = make([], LocalDecider(), dry_run=False, replan_check=False, app_response_timeout_s=0.03)
    p.read_screen = AsyncMock()
    before = push(b, indicator("red"))
    after = indicator("green")
    execute = b.executor.execute
    seen = []

    async def click(cmd, frame):
        result = await execute(cmd, frame)
        if cmd.verb == "click":
            push(b, after)
        return result

    async def stream(messages, *, images, **kwargs):
        seen.append(images[-1].seq)
        if len(seen) == 1:
            yield "click 3 4\n"
            return
        push(b, indicator(color))
        yield 'done "saved"\n'

    b.executor.execute = click
    p.stream = stream
    result = asyncio.run(b.run("Save"))
    assert seen == [before.seq, after.seq]
    assert result.status == status and result.verified_p is None
    assert sum(event.kind == "mouse_down" for event in backend.posted) == 1
    p.read_screen.assert_not_awaited()


def test_budget_is_reserved_before_any_model_stream_or_input():
    b, p, backend, _ = make(["click 2 2\n"], task_max_image_bytes=10)
    push(b, screen())
    r = asyncio.run(b.run("click"))
    assert r.status == "error" and "budget" in r.error
    assert r.usage["requests"] == 0 and r.usage["refused"] == 1
    assert not backend.posted and not p.calls


def test_planner_sees_click_result_and_finishes_in_two_requests():
    b, p, backend = desktop(["click 3 4\n", 'done "周日已高亮"\n'], task_max_requests=2)
    p.stream = Mock(wraps=p.stream)
    p.read_screen = AsyncMock()
    r = asyncio.run(b.run("点击周日"))
    assert r.status == "done" and r.verified_p is None
    assert r.usage["by_stage"] == {"plan": 2} and r.usage["refused"] == 0
    first, second = [call.kwargs["images"][-1] for call in p.stream.call_args_list]
    assert first.seq < second.seq and second.seq == b.ring.seq
    assert sum(event.kind == "mouse_down" for event in backend.posted) == 1
    p.read_screen.assert_not_awaited()


def test_planner_must_fit_the_same_budget_and_cannot_replay():
    b, p, backend = desktop(['click 3 4\ndone "saved"\n'], task_max_requests=1)
    p.read_screen = AsyncMock()
    r = asyncio.run(b.run("保存文档"))
    assert r.status == "unverified" and "budget" in r.error
    assert sum(event.kind == "mouse_down" for event in backend.posted) == 1
    assert r.usage["by_stage"] == {"plan": 1} and r.usage["refused"] == 1
    p.read_screen.assert_not_awaited()


def test_structured_receipts_are_shared_then_cleared():
    b, p, _ = desktop(["click 2 3\n", "click 5 6\n", 'done "saved"\n'])
    p.read_screen = AsyncMock()
    r = asyncio.run(b.run("打开文档然后保存"))
    assert r.status == "done"
    assert '"receipt_counts":{"ack":1}' in p.calls[1]["messages"][-1].content
    final = p.calls[2]["messages"][-1].content
    assert '"receipt_counts":{"ack":2}' in final
    assert '"requested_order_to_check":["打开文档","保存"]' in final
    assert r.usage["by_stage"] == {"plan": 3}
    p.read_screen.assert_not_awaited()
    assert b.progress.snapshot("") == {}


def test_bounded_journal_forgets_old_generation():
    memory = Progress()
    f = screen()
    for i in range(32):
        memory.record(f, i, "type", "ack")
    assert len(memory.recent) == 10 and memory.counts["ack"] == 32
    memory.sync(screen(hold_generation=2))
    assert memory.snapshot("") == {}


@pytest.mark.parametrize("name", ["task_max_requests", "task_max_image_bytes"])
def test_limits_are_nonnegative_and_work_through_environment(tmp_path, monkeypatch, name):
    path = tmp_path / "prefs.toml"
    path.write_text("")
    monkeypatch.setenv("FREEFALL_" + name.upper(), "12")
    assert getattr(load_config(path), name) == 12
    with pytest.raises(ConfigError, match=name):
        load_config(path, {name: -1})


@pytest.mark.parametrize("area", ["【10,10,50,60】", "［１０，１０，５０，６０］", "〔10,10,50,60〕"])
def test_full_width_region_does_not_send_the_desktop(area):
    b, p, _, _ = make([])
    push(b, screen())
    p.read_screen = AsyncMock(return_value=MATCH)
    assert asyncio.run(b.run(f"/观察 {area} 已完成")).status == "done"
    (crop,) = p.read_screen.await_args.args[1]
    assert (crop.width, crop.height) == (50, 60)


def test_queued_hold_before_reader_runs_prevents_upload_and_charge():
    b, p, _, _ = make([])
    f = push(b, screen())
    p.read_screen = AsyncMock(return_value=MATCH)

    async def run():
        asyncio.get_running_loop().call_soon(setattr, b, "frames_held", lambda: ("paused", 0))
        assert await observation._check(b, {}, [f], timeout=1) is None

    asyncio.run(run())
    assert not p.read_screen.called and b.usage.calls.total() == 0
