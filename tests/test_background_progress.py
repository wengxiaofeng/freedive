"""Bounded keyboard batches, visible progress and uncertain native click receipts."""

import asyncio

import pytest

from brain_host import as_brain_host
from freefall import instant
from freefall.brain.prompt import build_context, system_prompt
from freefall.commands import MAX_ACT_LINES
from freefall.providers.fake import FakeProvider
from test_brain import _live, _screen_moves_after_each_action
from test_server import ack, client, frame, send, until
from test_background_recovery import refuse


@pytest.mark.parametrize("text", ["press up, right, down 3 times", "按方向键上、右、下重复3次"])
def test_ordered_navigation_is_only_individual_keys(text):
    assert instant.plan(instant.match(text), 200, 100) == ["press up", "press right", "press down"] * 3


@pytest.mark.parametrize(
    "text",
    [
        "press up, ctrl+right",
        "press up, return",
        "press up, rİght",
        "press up,\rdown",
        "press up, down until a new page",
        f"press up {MAX_ACT_LINES + 1} times",
        "press up, down 0 times",
        "按方向键左，右并发送",
    ],
)
def test_context_or_unbounded_input_stays_with_planner(text):
    assert instant.match(text) is None


def test_native_file_guidance_is_scoped_to_mac_app():
    mac = system_prompt(platform="macos", app_client=True)
    assert "cmd+shift+g" not in mac and "wait 350" not in mac and "Prefer keyboard shortcuts" not in mac
    for hint in ("Finder list", "location control", "Numbers select"):
        assert hint in mac
        assert hint not in system_prompt(platform="macos", app_client=False)
        assert hint not in system_prompt(platform="windows", app_client=True)


def test_arrow_receipts_do_not_drop_the_first_moves_or_count_a_rejection():
    b, *_ = _live([])
    rows = ["press up (error: stale_target)"] + ["press left (ok)", "press right (ok)"] * 9
    text = build_context(
        task="navigate", frame=b.ring.newest(), turn=2, max_turns=6, held="", confirmed=rows, feedback=[]
    )
    assert "arrow receipts (18," in text
    assert "left right " * 8 + "left right" in text


def _changing(script, *, extra=2, turns=2):
    b, *_ = _live(script, max_turns=turns, background=True, progress_turns=extra)
    _screen_moves_after_each_action(b)
    execute = b.executor.execute

    async def update(cmd, image):
        result = await execute(cmd, image)
        b.ring.newest().t = b.clock.now() + 0.001
        return result

    b.executor.execute = update
    return b


def test_progress_can_earn_one_turn_at_a_time_and_still_stops():
    b = _changing([f"click {i} 10\n" for i in (10, 30, 50, 70, 90)])
    result = asyncio.run(b.run("adjust each setting"))
    assert (result.status, result.turns) == ("max_turns", 4)
    assert b.cfg.max_turns == 2


@pytest.mark.parametrize(
    "extra,repeat,expected",
    [(1, False, 4), (0, False, 3), (1, True, 3)],
)
def test_prior_progress_can_leave_room_for_a_fresh_observation(extra, repeat, expected):
    # The third plan is interrupted without completing a step. It must never
    # grant credit of its own or replay the commands from the previous plans.
    b = _changing(["click 10 10\n", f"click {10 if repeat else 30} 10\n", 'done "checked"\n'], turns=3, extra=extra)
    original = b._turn

    async def interrupted(turn):
        if turn == 3:
            b.interrupt("needs_replan")
            return 0, True
        return await original(turn)

    b._turn = interrupted
    result = asyncio.run(b.run("adjust both controls"))
    assert result.turns == expected
    assert b.cfg.max_turns == 3
    assert b._earned_turns == expected - 3


@pytest.mark.parametrize("same,limit", [(True, 2), (False, 0)])
def test_same_click_on_motion_and_explicit_cap_do_not_extend(same, limit):
    b = _changing(["click 10 10\n", "click 10 10\n" if same else "click 40 30\n"], extra=limit)
    assert asyncio.run(b.run("adjust each setting")).turns == 2


def test_static_screens_do_not_grant_extra_turns():
    b, *_ = _live(["press right\n", "press left\n"], max_turns=2, background=True, progress_turns=3)
    assert asyncio.run(b.run("navigate")).turns == 2


@pytest.mark.parametrize("replay", [False, True])
def test_uncertain_click_discards_tail_and_only_replans_on_new_frame(monkeypatch, replay):
    as_brain_host(monkeypatch, "macos")

    async def run():
        # The signed Mac client can omit platform, in which case the host resolves it.
        async with client("background", target_app="FixtureApp") as (ws, s):
            assert s.brain_config().progress_turns == 4
            s.cfg.max_turns = 3
            assert s.brain_config().progress_turns == 0
            again = "click 10 10" if replay else "press right"
            model = FakeProvider(script=["click 10 10\npress down\n", again + '\ndone "ok"\n'])
            b = s.brain(planning=True, model=model)
            b.cfg.verify_done = False
            b.cfg.early_done_threshold = None
            b.cfg.app_response_timeout_s = 0.02
            work = asyncio.create_task(b.run("open the panel and choose right"))
            command = (await until(ws, "computer.commands"))["cmds"][0]
            await refuse(ws, command, "ax_press_unconfirmed")
            await asyncio.sleep(0.06)
            assert len(model.calls) == 1 and not work.done()
            await ws.send(frame(18, "black"))
            await send(ws, "media.frame.meta", seq=18, display=7)
            if not replay:
                for expected in ("press right", 'done "ok"'):
                    command = (await until(ws, "computer.commands"))["cmds"][0]
                    assert command["line"] == expected and command["frame_seq"] == 18
                    await ack(ws, command)
            result = await asyncio.wait_for(work, 3)
            assert result.status == ("unverified" if replay else "done")
            msg = model.calls[1]["messages"][-1].content
            assert "may already have taken effect" in msg and "it did not run" not in msg
            assert '"unknown":1' in msg

    asyncio.run(run())
