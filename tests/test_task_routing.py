"""User task identity, controls and recording policy across local/model handoffs."""

import asyncio
from unittest.mock import Mock

import pytest

from freefall.brain.loop import RunResult
from freefall.providers.fake import FakeProvider
from freefall.server.dispatch import SessionBrain
from test_browser_wire import QUERY, SEARCH, receipt
from test_codex_session import audio
from test_early_stt import voiced
from test_local_controls_pending import begin, publish
from test_local_skills import CHECK, FIND
from test_local_tabs import tabs
from test_open_tabs import ready
from test_routines import app


def test_control_miss_restores_stop_corrections_and_speech_pause(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, elements=[FIND]) as client:
            s = client.session
            s.cfg.provider = "chatgpt:"
            started = asyncio.Event()
            steer = Mock(return_value=True)

            async def planning(brain, goal):
                assert goal == "点击搜索按钮"
                assert brain.recording is None
                started.set()
                await asyncio.Future()

            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: FakeProvider())
            monkeypatch.setattr(SessionBrain, "run", planning)
            monkeypatch.setattr(SessionBrain, "steer", steer)
            await client.receive("input.text.append", text="点击搜索按钮")
            job, key = s.job, s.current
            client.frame()  # The target vanished after matching, before replay.
            await asyncio.wait_for(started.wait(), 1)
            assert not client.lines and s.can_steer()
            await client.receive("input.text.append", text="只观察", expected_task_id=str(key))
            steer.assert_called_once_with("只观察")
            audio(s, voiced(100))
            assert s.planning.speech_paused
            await client.receive("input.text.append", text="停止", expected_task_id=str(key))
            assert s.job is job and job.cancelled() and not s.turn_busy()
            assert s.planning is None and client.data("task.updated")[-1]["state"] == "stopped"
            assert len(s.tasks.list()) == 1

    asyncio.run(run())


def test_typed_stop_can_cancel_a_local_button_while_awaiting_ack(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, elements=[FIND]) as client:
            client.reply = None
            await client.receive("input.text.append", text="点击搜索按钮")
            await asyncio.wait_for(client.blocked.wait(), 1)
            await client.receive("input.text.append", text="停止")
            assert client.session.job.cancelled()
            assert client.data("task.updated")[-1]["state"] == "stopped"
            assert client.lines == ["press #2"]

    asyncio.run(run())


def test_revising_a_pending_click_cannot_teach_the_new_action_under_the_old_name(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            client.session.owner = True
            planner = FakeProvider(script=['press #7\ndone "完成"\n'])
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
            seq = await begin(client)
            await client.receive("input.text.append", text="改为点击收藏按钮")
            await publish(client, seq, FIND, dict(FIND, title="收藏", n=7))
            await client.session.job
            done = client.data("task.updated")[-1]
            assert client.lines == ["press #7", 'done "完成"'] and done["state"] == "done"
            assert "routine" not in done and client.session._skill_candidate is None

    asyncio.run(run())


async def propose(client, monkeypatch, action):
    """Use a stub only for the read-only observation. Any later planner call fails."""
    s = client.session
    s.owner = True
    s.cfg.provider = "local:mock"

    async def watch(brain, goal):
        assert goal == "/观察 就绪"
        return RunResult("done", summary="已就绪")

    with monkeypatch.context() as m:
        m.setattr("freefall.server.session.get_provider", lambda *_: FakeProvider())
        m.setattr(SessionBrain, "run", watch)
        await client.ask(f"/观察 就绪 => {action}")
    (key,) = s.watch_actions.pending
    assert not client.lines and action not in str(s.tasks.list())
    return key


async def check_one_shot(client, key):
    s = client.session
    assert key not in s.watch_actions.pending and len(s.tasks.list()) == 2
    assert s.tasks.get(key).title == "Watch #1 · follow-up"
    assert client.data("task.updated")[-1]["task_id"] == key
    assert "routine" not in client.data("task.updated")[-1] and s._skill_candidate is None
    with pytest.raises(ValueError, match="no pending"):
        await client.receive("input.text.append", text=f"/继续 {key}")


def test_confirmed_app_and_tab_use_the_same_verified_local_path_once(tmp_path, monkeypatch):
    async def run():
        async with tabs(tmp_path, monkeypatch) as client:
            key = await propose(client, monkeypatch, "打开飞书，点击字节圈")
            ready(client)
            query = await client.begin(f"/继续 {key}")
            assert query["app"] == "飞书" and query["tab_label"] == "字节圈"
            client.reply = {"ok": True, "observed": {"tab_selected": "1", "via": "ax-tab"}}
            assert await client.finish() == "done"
            assert client.lines == ['open "飞书"', "click 32 41"]
            await check_one_shot(client, key)

    asyncio.run(run())


def test_confirmed_browser_action_uses_the_proposal_id_and_local_receipt(tmp_path, monkeypatch):
    async def run():
        monkeypatch.delenv("FREEFALL_SEARCH_ENGINE", raising=False)
        async with tabs(tmp_path, monkeypatch) as client:
            client.session.capabilities.add("browser.navigate")
            key = await propose(client, monkeypatch, QUERY)
            client.reply = receipt("url")
            await client.receive("task.activate", task_id=str(key))
            await client.session.job
            assert client.lines == [SEARCH] and client.session.tasks.get(key).status == "done"
            assert "天气" not in str(client.data("task.updated"))
            await check_one_shot(client, key)

    asyncio.run(run())


def test_confirmed_generic_tab_miss_plans_the_actual_goal_without_recording(tmp_path, monkeypatch):
    async def run():
        async with tabs(tmp_path, monkeypatch) as client:
            s = client.session
            s.target_app, s.capture_mode = "FixtureApp", "app"
            key = await propose(client, monkeypatch, "点击日历")
            await client.begin(f"/继续 {key}")
            requests = []

            async def plan(brain, goal):
                requests.append((goal, brain.revised_task, brain.recording))
                return RunResult("done", summary="完成")

            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: FakeProvider())
            monkeypatch.setattr(SessionBrain, "run", plan)
            assert await client.finish("missing") == "done"
            assert requests == [("点击日历", True, None)] and not client.lines
            await check_one_shot(client, key)

    asyncio.run(run())


@pytest.mark.parametrize("late", [False, True])
def test_confirmed_private_control_reads_the_real_goal_without_teaching_it(tmp_path, monkeypatch, late):
    async def run():
        async with app(tmp_path, monkeypatch, elements=[FIND]) as client:
            key = await propose(client, monkeypatch, "点击搜索按钮")
            if late:
                seq = await begin(client, f"/继续 {key}")
                await publish(client, seq, CHECK, dict(FIND, n=7))
                await client.session.job
            else:
                await client.ask(f"/继续 {key}")
            assert client.lines == ["press #7" if late else "press #2"]
            await check_one_shot(client, key)

    asyncio.run(run())
