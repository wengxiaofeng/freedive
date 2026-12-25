"""The planner, capture and dispatcher run concurrently. Never trust their relative timing."""

import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_brain import make
from test_codex_feedback import push, screen
from test_visual_review import desktop

from freefall import bench_arena as arena
from freefall.commands import parse_line
from freefall.server.dispatch import stale


def test_late_motion_before_tool_call_is_replanned(monkeypatch):
    init = arena.Board.__init__

    def delayed(board, case, seed):
        init(board, case, seed)
        board.delay = 0.285

    monkeypatch.setattr(arena.Board, "__init__", delayed)
    result = asyncio.run(arena.trial("motion", 7, arena.PixelPlanner()))
    assert result["passed"] and result["errors"] == 0 and result["actions"] == 1


def test_no_action_and_no_evidence_cannot_verify_a_save():
    b, p, backend = desktop(['done "saved"\n'])
    b.acting = nullcontext
    p.read_screen = AsyncMock()
    result = asyncio.run(b.run("Save the changes"))
    assert result.status == "unverified"
    assert not backend.posted and result.verified_p is None
    assert result.usage["by_stage"] == {"plan": 1}
    p.read_screen.assert_not_awaited()


@pytest.mark.parametrize("delta", [-1, 1])
def test_wrong_sequence_ax_is_not_grounding_or_verification_evidence(delta):
    b, p, _, _ = make(['done "ok"\n'], verify_done=False)
    current = push(b, screen())
    table = SimpleNamespace(frame_seq=current.seq + delta, state_text=lambda: "wrong")
    b.elements = SimpleNamespace(wait_for=AsyncMock(return_value=table), for_frame=lambda *a: table)
    assert asyncio.run(b._app_state(current)) == ""
    assert asyncio.run(b.run("read")).status == "done"
    assert b.table is None and "wrong" not in p.calls[0]["messages"][1].content


def test_explicit_multiframe_does_not_send_an_earlier_task():
    b, p, _, _ = make(['done "ok"\n'], frames_per_turn=4, verify_done=False)
    push(b, screen("red"))
    push(b, screen("blue"))
    asyncio.run(b.run("read"))
    assert p.calls[0]["images"] == 1


@pytest.mark.parametrize("held", [True, False])
def test_seed_onset_includes_only_allowed_reference_and_current(held):
    b, p, _, _ = make(['done "ok"\n'], frames_per_turn=4, verify_done=False)
    old = push(b, screen("red", hold_generation=int(held)))
    b.seed_reference(old)
    push(b, screen("white"))
    current = push(b, screen("green"))
    seen = []

    async def stream(messages, *, images, **kwargs):
        seen.append((messages[-1].content, [f.seq for f in images]))
        yield 'done "ok"\n'

    p.stream = stream
    asyncio.run(b.run("点这里"))
    assert seen[0][1] == ([current.seq] if held else [old.seq, current.seq])
    assert ("Speech began" in seen[0][0]) is not held
    assert b._initial_reference is None and not b._vision.frames


def test_new_mapping_and_young_coordinate_targets_are_checked():
    frame = screen()
    assert stale(parse_line("click 10 10"), frame, screen("black"), 0.01)
    assert stale(parse_line("double 10 10"), frame, screen(scale=2), 0.02)
    assert not stale(parse_line("click 10 10"), frame, screen("#fcfcfc"), 0.01)


@pytest.mark.parametrize(
    "task",
    [
        "先检查是否存在错误，然后保存文件",
        "帮我看看数据，然后点击提交",
        "Where is Settings? Then click it.",
        "How much is it? Then buy it.",
        "请问这是哪个页面？然后提交",
    ],
)
def test_question_followed_by_action_does_not_skip_verification(task):
    b, p, backend = desktop(['done "saved"\n'])
    b.acting = nullcontext
    p.read_screen = AsyncMock()
    r = asyncio.run(b.run(task))
    assert r.status == "unverified" and not backend.posted
    assert r.usage["by_stage"] == {"plan": 1}
    p.read_screen.assert_not_awaited()


def test_change_after_moving_prevents_mouse_down_and_further_actions():
    b, _, backend, _ = make(
        ['move 10 10\nhold mouse\nrelease mouse\ndone "ok"\n'], verify_done=False, replan_check=False, max_turns=1
    )
    push(b, screen("white"))
    execute = b.executor.execute

    async def move(cmd, frame):
        result = await execute(cmd, frame)
        if cmd.verb == "move":
            push(b, screen("black"))
        return result

    b.executor.execute = move
    assert asyncio.run(b.run("draw")).status != "done"
    assert [e.kind for e in backend.posted] == ["mouse_move"]
    assert not b.gate.held


def test_stop_while_waiting_for_ax_cannot_upload_the_first_image():
    b, p, backend, _ = make(['done "saved"\n'], verify_done=False)

    async def stopped():
        b.killswitch.trigger("stop")

    b.front_bundle = stopped
    result = asyncio.run(b.run("save"))
    assert result.status == "stopped"
    assert not p.calls and not backend.posted and result.usage["images"] == 0


@pytest.mark.parametrize(("captured", "status"), [(12.4, "unverified"), (12.5, "unverified"), (12.6, "done")])
def test_late_metadata_cannot_turn_a_pre_click_frame_into_confirmation(captured, status):
    b, p, backend = desktop()
    p.read_screen = AsyncMock()
    execute = b.executor.execute
    seen = []

    async def click(cmd, frame):
        result = await execute(cmd, frame)
        if cmd.verb == "click":
            result.posted_client_t = 12.5
        return result

    async def stream(messages, *, images, **kwargs):
        frame = images[-1]
        seen.append(frame.seq)
        if len(seen) == 1:
            yield "click 10 10\n"
        else:
            # The JPEG reached the planner first. Its capture timestamp arrives before done.
            frame.meta["captured"] = captured
            yield 'done "saved"\n'

    b.executor.execute = click
    p.stream = stream
    result = asyncio.run(b.run("Save"))
    assert len(seen) == 2 and seen[0] < seen[1]
    assert result.status == status and result.verified_p is None
    assert sum(e.kind == "mouse_down" for e in backend.posted) == 1
    p.read_screen.assert_not_awaited()


def test_external_completion_decision_cannot_exceed_request_budget():
    b, _, _, d = make(['done "saved"\n'], dry_run=False, task_max_requests=1)
    b.acting = nullcontext
    result = asyncio.run(b.run("save"))
    assert result.status == "unverified"
    assert result.usage["by_stage"] == {"plan": 1} and result.usage["refused"] == 1
    assert not d.calls


@pytest.mark.parametrize("watching", [False, True])
def test_stop_while_preparing_codex_thread_sends_no_user_input(monkeypatch, watching):
    from freefall.providers.chatgpt import ChatGPTProvider
    from test_chatgpt_provider import requests, run_memory, waiting_turn

    b, _, backend, _ = make([], verify_done=False)
    original = ChatGPTProvider._thread_for

    async def started(provider, client, instructions):
        thread_id = await original(provider, client, instructions)
        b.killswitch.trigger("stop during warm-up")
        return thread_id

    async def run(p):
        b.provider = p
        async with asyncio.timeout(1):
            return await b.run("/观察 保存完成" if watching else "保存文件")

    monkeypatch.setattr(ChatGPTProvider, "_thread_for", started)
    result, t = run_memory(waiting_turn, run)
    assert result.status == "stopped" and not backend.posted
    assert requests(t, "thread/start") and not requests(t, "turn/start")


def test_revised_goal_and_model_echo_are_not_recorded_in_run_events():
    b, p, _, _ = make(['done "private edit"\n'], verify_done=False)
    b.revised_task = True
    events = []
    b.telemetry = SimpleNamespace(event=lambda event, **fields: events.append((event, fields)))
    result = asyncio.run(b.run("private edit"))
    assert "private edit" in p.calls[0]["messages"][-1].content
    assert "private edit" not in repr(events)
    assert events[-1][1]["usage"] == result.usage
