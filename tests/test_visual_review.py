"""Completion in the task's own planning turns. No network, apps or OS input."""

import asyncio
from itertools import cycle
from unittest.mock import AsyncMock

import pytest
from PIL import Image, ImageDraw
from test_brain import make
from test_chatgpt_provider import note, requests, run_memory, tool_request
from test_codex_feedback import push, reply, screen

from freefall.brain.completion import CompletionReview
from freefall.brain.cycles import ActionCycles
from freefall.capture.gate import encode_jpeg
from freefall.commands import Command, parse_line
from freefall.decide.local import LocalDecider
from freefall.elements import ElementStore


def desktop(scripts=None, *, click_frame=None, **options):
    opts = dict(dry_run=False, app_response_timeout_s=0.03, max_turns=6, replan_check=False)
    b, p, backend, _ = make(scripts or [], LocalDecider(), **{**opts, **options})
    push(b, screen("grey"))
    execute = b.executor.execute
    colors = cycle(("red", "green", "blue", "white", "red", "green"))

    async def click(cmd, frame):
        result = await execute(cmd, frame)
        if cmd.verb == "click":
            after = click_frame() if click_frame else screen(next(colors))
            if after is not None:
                push(b, after)
        return result

    b.executor.execute = click
    return b, p, backend


def forecast(selected=False, banner="white"):
    """Changing only the tab highlight is enough to see which day is selected."""
    frame = screen()
    image = Image.new("RGB", (frame.width, frame.height), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 100, 319, 199), fill=banner)
    draw.rectangle((200, 40, 275, 66), fill="gold" if selected else "white")
    draw.text((210, 48), "Sunday", fill="black")
    frame.jpeg = encode_jpeg(image)
    return frame


def codex_task(b, task, turn, on_steer=None):
    async def run(provider):
        b.provider = provider
        async with asyncio.timeout(3):
            return await b.run(task)

    result, t = run_memory(turn, run, on_steer)
    assert all(thread["dynamicTools"] for thread in requests(t, "thread/start"))
    assert all("outputSchema" not in v for v in requests(t, "turn/start"))
    return result, t


@pytest.mark.parametrize("early_done", [False, True])
def test_sunday_highlight_reaches_the_same_codex_task_before_done(early_done):
    task = "打开浏览器，搜索天气，点击周日"
    opened, before, selected = screen("white"), forecast(), forecast(True)
    b, _, backend = desktop(task_max_requests=4, click_frame=lambda: selected)
    execute = b.executor.execute

    async def browser(cmd, frame):
        result = await execute(cmd, frame)
        if cmd.verb in ("open", "press"):
            push(b, {"open": opened, "press": before}[cmd.verb])
        return result

    b.executor.execute = browser
    lines = [
        'open "Safari"',
        'type "天气"\npress return',
        "click 230 52" + ('\ndone "已点击"' if early_done else ""),
        'done "已看到周日高亮"',
    ]

    async def turn(t):
        i = len(requests(t, "turn/start")) - 1
        reply(t, lines[i], f"U{i + 1}" if i else "U")

    result, t = codex_task(b, task, turn)
    assert result.status == "done" and result.summary == "已看到周日高亮"
    assert result.verified_p is None and result.usage["by_stage"] == {"plan": 4}
    assert [e.text for e in backend.posted if e.kind == "unicode"] == ["天气"]
    assert sum(e.kind == "key_down" and e.key == "return" for e in backend.posted) == 1
    assert sum(e.kind == "mouse_down" for e in backend.posted) == 1
    turns = requests(t, "turn/start")
    assert len(requests(t, "thread/start")) == 1
    assert [v["threadId"] for v in turns] == ["T"] * 4 and task in turns[0]["input"][-1]["text"]
    for prompt, frame in zip(turns[1:], (opened, before, selected), strict=True):
        assert prompt["input"][-2]["url"] == frame.data_url()
    if early_done:
        assert "Do not repeat" in turns[-1]["input"][-1]["text"]


def test_result_arriving_before_codex_finishes_keeps_the_thread_but_drops_late_lines():
    b, _, backend = desktop(replan_check=True, click_frame=lambda: screen("green", windows=2))

    async def turn(t):
        if len(requests(t, "turn/start")) == 1:
            t.from_codex.put_nowait(tool_request("click 10 10"))
            while not b._updates.batch_closed:
                await asyncio.sleep(0.005)
            # A second batch from the old view is stale even on the same thread.
            late = tool_request("click 50 50")
            late["id"], late["params"]["callId"] = 1001, "late"
            t.from_codex.put_nowait(late)
            t.from_codex.put_nowait(note("turn/completed", turn={"id": "U", "status": "completed"}))
        else:
            reply(t, 'done "周日已选中"', "U2")

    result, t = codex_task(b, "点击周日", turn)
    assert result.status == "done" and result.usage["by_stage"] == {"plan": 2}
    assert [r["threadId"] for r in requests(t, "turn/start")] == ["T", "T"]
    assert sum(e.kind == "mouse_down" for e in backend.posted) == 1


def test_ax_table_disappearing_does_not_restart_codex_or_offer_stale_ids():
    b, _, _ = desktop(element_commands=True)
    b.elements = ElementStore()
    button = dict(n=7, role="AXButton", title="Sunday", x=10, y=10, w=70, h=30)

    def report(rows):
        seq = b.ring.seq
        b.elements.receive(dict(table=f"tab{seq}", frame_seq=seq, frame=[320, 200], elements=rows))

    report([button])
    execute = b.executor.execute

    async def act(cmd, frame):
        res = await execute(cmd, frame)
        if cmd.verb == "click":
            report([])
        return res

    b.executor.execute = act

    async def turn(t):
        if len(requests(t, "turn/start")) == 1:
            reply(t, "click 180 90")
        else:
            reply(t, 'done "selected"', "U2")

    result, t = codex_task(b, "Click Sunday", turn)
    assert result.status == "done"
    first, last = requests(t, "turn/start")
    assert first["threadId"] == last["threadId"]
    assert "#7" in first["input"][-1]["text"] and "#7" not in last["input"][-1]["text"]


def test_planner_can_repair_an_early_done_with_a_different_action():
    b, _, backend = desktop()

    async def turn(t):
        n = len(requests(t, "turn/start"))
        if n == 1:
            reply(t, 'click 10 10\ndone "saved"')
        elif n == 2:
            reply(t, "click 20 10", "U2")
        else:
            reply(t, 'done "The green save indicator is present."', "U3")

    result, t = codex_task(b, "Save the changes", turn)
    assert result.status == "done" and result.verified_p is None
    assert result.summary == "The green save indicator is present."
    assert sum(e.kind == "mouse_down" for e in backend.posted) == 2
    turns = requests(t, "turn/start")
    assert [v["threadId"] for v in turns] == ["T"] * 3
    assert [v["input"][-2]["url"] for v in turns[1:]] == [screen(c).data_url() for c in ("red", "green")]


def test_correction_discards_the_old_done_and_allows_the_new_instruction():
    b, _, backend = desktop()

    async def turn(t):
        n = len(requests(t, "turn/start"))
        if n == 1:
            reply(t, 'click 10 10\ndone "wrong"')
        elif n == 2:
            assert b.steer("Click the same control once more")
        elif n == 3:
            reply(t, "click 10 10", "U3")
        else:
            reply(t, 'done "right"', "U4")

    result, t = codex_task(b, "Click the toggle", turn)
    assert result.status == "done" and result.summary == "right"
    assert sum(e.kind == "mouse_down" for e in backend.posted) == 2
    turns = requests(t, "turn/start")
    # The abandoned turn retires its thread. The correction and subsequent
    # observation share the replacement planner thread.
    assert [v["threadId"] for v in turns] == ["T", "T", "T2", "T2"]
    assert "same control once more" in turns[-1]["input"][-1]["text"]
    assert {"turnId": "U2", "threadId": "T"} in requests(t, "turn/interrupt")


def test_correction_accepted_in_the_observation_turn_can_request_another_click():
    b, _, backend = desktop()

    async def turn(t):
        n = len(requests(t, "turn/start"))
        if n == 1:
            reply(t, 'click 10 10\ndone "one"')
        elif n == 2:
            while not b.provider.can_steer:
                await asyncio.sleep(0)
            assert b.steer("Click the same control once more")
        else:
            reply(t, 'done "two"', "U3")

    async def accept(t, msg):
        t.from_codex.put_nowait({"id": msg["id"], "result": {"turnId": "U2"}})
        echoed = {"type": "userMessage", "clientId": msg["params"]["clientUserMessageId"]}
        t.from_codex.put_nowait(note("item/started", turnId="U2", item=echoed))
        reply(t, "click 10 10", "U2")

    result, t = codex_task(b, "Click the toggle", turn, accept)
    assert len(requests(t, "turn/steer")) == 1 and len(requests(t, "thread/start")) == 1
    assert sum(e.kind == "mouse_down" for e in backend.posted) == 2
    assert result.status == "done" and result.summary == "two"


def test_failed_observation_turn_cannot_report_success_or_replay_the_click():
    b, _, backend = desktop()

    async def turn(t):
        if len(requests(t, "turn/start")) == 1:
            reply(t, 'click 10 10\ndone "saved"')
        else:
            t.from_codex.put_nowait(note("error", turnId="U2", error={"message": "unavailable"}))

    result, t = codex_task(b, "Save", turn)
    assert result.status in ("error", "unverified") and result.verified_p is None
    assert sum(e.kind == "mouse_down" for e in backend.posted) == 1
    assert len(requests(t, "turn/start")) == 2


def test_speech_pause_discards_the_in_flight_done_and_waits_for_the_correction():
    b, _, backend = desktop()
    paused = asyncio.Event()
    release = None

    async def turn(t):
        nonlocal release
        n = len(requests(t, "turn/start"))
        if n == 1:
            reply(t, 'click 10 10\ndone "old"')
        elif n == 2:
            release = b.pause_for_speech()
            paused.set()
            reply(t, 'done "stale"', "U2")
        elif n == 3:
            reply(t, "click 20 10", "U3")
        else:
            reply(t, 'done "Monday selected"', "U4")

    async def run(provider):
        async with asyncio.timeout(3):
            b.provider = provider
            job = asyncio.create_task(b.run("Click Sunday"))
            await paused.wait()
            await asyncio.sleep(0.05)
            assert b.speech_paused and not job.done()
            assert b.steer("Click Monday instead")
            release()
            return await job

    result, t = run_memory(turn, run)
    assert result.status == "done" and result.summary == "Monday selected"
    assert "Click Monday instead" in requests(t, "turn/start")[-1]["input"][-1]["text"]
    assert sum(e.kind == "mouse_down" for e in backend.posted) == 2


@pytest.mark.parametrize("mode", ["dry", "guide", "disabled", "question", "no-action", "no-images"])
def test_only_real_operations_need_a_post_action_view(mode):
    task = "What color is selected?" if mode == "question" else "点击周日"
    plan = {
        "guide": 'say "Click Sunday."\n',
        "question": 'answer "Yellow."\n',
        "no-action": "",
    }.get(mode, "click 10 10\n")
    b, p, _ = desktop(
        [plan + 'done "complete"\n'], dry_run=mode == "dry", guide=mode == "guide", verify_done=mode != "disabled"
    )
    p.supports_images = mode != "no-images"
    p.read_screen = AsyncMock()
    result = asyncio.run(b.run(task))
    assert result.status == ("unverified" if mode in ("no-action", "no-images") else "done")
    assert len(p.calls) == 1
    p.read_screen.assert_not_awaited()


@pytest.mark.parametrize("mode", ["missing", "stale", "unchanged"])
def test_a_done_after_a_click_requires_a_fresh_response(mode):
    b, p, backend, _ = make(
        ["click 10 10\n", 'done "saved"\n'],
        LocalDecider(),
        dry_run=False,
        replan_check=False,
        app_response_timeout_s=0.02,
    )
    push(b, screen("grey"))
    execute = b.executor.execute

    async def click(cmd, frame):
        result = await execute(cmd, frame)
        if cmd.verb == "click":
            result.posted_client_t = 12.5
            if mode == "stale":
                # The JPEG arrived late but was captured before the click.
                push(b, screen("green", captured=12.4))
            elif mode == "unchanged":
                heartbeat = screen("grey", captured=12.6)
                heartbeat.changed = False
                push(b, heartbeat)
        return result

    b.executor.execute = click
    result = asyncio.run(b.run("Save"))
    assert result.status == "unverified" and result.verified_p is None
    assert len(p.calls) == 2 and sum(e.kind == "mouse_down" for e in backend.posted) == 1


@pytest.mark.parametrize("change", ["held", "privacy-reset", "reverted", "reverted-banner", "banner", "heartbeat"])
def test_only_current_visible_selection_can_finish_while_the_planner_answers(change):
    b, p, backend = desktop(
        ["click 230 52\n", 'done "Sunday selected"\n'], frames_held_max_s=0.03, click_frame=lambda: forecast(True)
    )
    push(b, forecast())
    stream = p.stream

    async def observe(messages, *, images, **kwargs):
        if p.calls:
            assert images[-1].jpeg == forecast(True).jpeg
            if change == "held":
                b.frames_held = lambda: ("privacy", b.clock.now())
            else:
                latest = forecast(not change.startswith("reverted"), "skyblue" if "banner" in change else "white")
                if change == "privacy-reset":
                    latest.meta["hold_generation"] = 1
                push(b, latest)
        async for part in stream(messages, images=images, **kwargs):
            yield part

    p.stream = observe
    result = asyncio.run(b.run("点击周日"))
    assert result.status == ("done" if change in ("banner", "heartbeat") else "unverified")
    assert result.verified_p is None and len(p.calls) == 2
    assert sum(e.kind == "mouse_down" for e in backend.posted) == 1


@pytest.mark.parametrize(
    ("display", "selected", "status"), [(7, True, "done"), (8, True, "unverified"), (7, False, "unverified")]
)
def test_latest_result_waits_for_display_mapping_before_checking_the_target(display, selected, status):
    def mapped(active):
        frame = forecast(active)
        frame.meta.update(display=7, scale=2, meta_received=True)
        return frame

    b, p, _ = desktop(["click 230 52\n", 'done "Sunday selected"\n'], click_frame=lambda: mapped(True))
    push(b, mapped(False))
    stream = p.stream

    async def observe(*args, **kwargs):
        if p.calls:
            latest = push(b, forecast(selected, "skyblue"))

            def meta():
                latest.meta.update(display=display, scale=2, meta_received=True)
                b.ring.notify()

            asyncio.get_running_loop().call_later(0.01, meta)
        async for part in stream(*args, **kwargs):
            yield part

    p.stream = observe
    assert asyncio.run(b.run("点击周日")).status == status


@pytest.mark.parametrize("limit", ["max_turns", "task_max_requests"])
def test_no_room_for_another_observation_never_replays_or_claims_success(limit):
    b, p, backend = desktop(['click 10 10\ndone "saved"\n'], **{limit: 1})
    result = asyncio.run(b.run("Save"))
    assert result.status == "unverified" and result.verified_p is None
    assert result.usage["by_stage"] == {"plan": 1} and len(p.calls) == 1
    assert sum(e.kind == "mouse_down" for e in backend.posted) == 1


@pytest.mark.parametrize("again", ["click 10 10", "click 10 10 left", "click 010 010", "click  10  10", "click(10,10)"])
@pytest.mark.parametrize("changed", [True, False])
def test_repeating_the_click_in_the_observation_turn_stops_the_rest_of_the_batch(changed, again):
    b, p, backend = desktop(
        ['click 10 10\ndone "saved"\n', f'{again}\npress return\ndone "again"\n'],
        click_frame=lambda: screen("green") if changed else None,
    )
    result = asyncio.run(b.run("Save"))
    assert sum(e.kind == "mouse_down" for e in backend.posted) == 1
    assert not any(e.kind.startswith("key") for e in backend.posted)
    assert result.status == "unverified" and result.summary == "saved"
    assert len(p.calls) == (2 if changed else 1)


@pytest.mark.parametrize("changed", [False, True])
def test_a_possible_send_never_types_or_submits_again_to_check_delivery(changed):
    b, p, backend = desktop(['type "hello"\npress return\ndone "sent"\n', 'type "hello again"\npress return\n'])
    execute = b.executor.execute

    async def send_message(cmd, frame):
        res = await execute(cmd, frame)
        if changed and cmd.verb == "press":
            push(b, screen("green"))
        return res

    b.executor.execute = send_message
    result = asyncio.run(b.run("Send hello to Sam in WhatsApp"))
    assert sum(e.kind == "key_down" and e.key == "return" for e in backend.posted) == 1
    assert sum(e.kind == "unicode" for e in backend.posted) == 1
    assert result.status == "unverified" and len(p.calls) == (2 if changed else 1)


@pytest.mark.parametrize(
    "first,again",
    [
        ("double 10 20", "click 10 20 left x2"),
        ("rightclick 10 20", "click 010 020 right"),
        ("press return", "key enter"),
        ('type "text"', "write 'text'"),
        ("press #1", "click #7"),
    ],
)
def test_verification_compares_the_parsed_action_across_aliases_and_new_ax_tables(first, again):
    button = dict(role="AXButton", title="Search", x=10, y=10, w=70, h=30)
    old = parse_line(first, width=128, height=96, elements={1: dict(button, n=1)})
    new = parse_line(again, width=128, height=96, elements={7: dict(button, n=7)})
    assert isinstance(old, Command) and isinstance(new, Command)
    review = CompletionReview()
    review.posted(old, turn=1)
    review.pending = "saved"
    assert review.blocks(new, sent=False)


@pytest.mark.parametrize("period", [2, 3])
@pytest.mark.parametrize("complete", [True, False])
def test_alternating_actions_ask_the_same_planner_once_and_block_the_next_repeat(period, complete):
    moves = ["click 10 10\n", "click 20 10\n", "click 30 10\n"][:period]
    last = 'done "Account is selected."\n' if complete else moves[0] + 'press return\ndone "wrong"\n'
    colors = cycle(("red", "blue", "green")[:period])
    b, p, backend = desktop([*moves, *moves, last], max_turns=9, click_frame=lambda: screen(next(colors)))
    p.read_screen = AsyncMock()
    result = asyncio.run(b.run("Select account"))
    if complete:
        assert result.status == "done" and result.summary == "Account is selected."
        assert result.verified_p is None
    else:
        assert result.status == "stuck" and f"{period}-step" in result.stuck_reason
    assert len(p.calls) == result.turns == 2 * period + 1
    assert sum(e.kind == "mouse_down" for e in backend.posted) == 2 * period
    assert not any(e.kind.startswith("key") for e in backend.posted)
    assert f"{period}-step" in p.calls[-1]["messages"][-1].content
    p.read_screen.assert_not_awaited()


def test_cycle_allows_slight_pixel_noise_but_not_a_new_context():
    guard = ActionCycles()
    frames = [screen((132 + i, 132, 132)) for i in range(4)]
    for i, frame in enumerate(frames):
        cycle = guard.record([str(i % 2)], frame, 1)
    assert cycle and cycle.period == 2
    assert guard.would_repeat(["0"], screen((132, 133, 132)), 1)
    assert not guard.would_repeat(["0"], screen("blue"), 1)
    assert not guard.would_repeat(["0"], frames[-1], 2)
    assert not guard.would_repeat(["0"], screen((132, 132, 132), hold_generation=2), 1)


def test_cycle_state_must_repeat_and_be_for_the_same_user_goal():
    guard = ActionCycles()
    for i in range(8):
        assert not guard.record([str(i % 2)], screen((i * 20, 0, 0)), 1)
    img = screen()
    for i in range(6):
        assert not guard.record([str(i % 2)], img, 2 + i // 3)
    assert guard.record(["0"], img, 3).period == 2
    assert not guard.record(["1"], None, 3)
    assert not guard.record(["0"], img, 3)
