"""An in-flight AX read can finish after the app submits a control request."""

import asyncio

import pytest

from freefall.elements import ElementStore
from freefall.providers.fake import FakeProvider
from freefall.server.local_controls import pending_control
from freefall.server.session import HEADER
from test_local_skills import CHECK, FIND, no_key, response
from test_local_tabs import tabs
from test_protocol_spec import jpeg
from test_routines import app


async def begin(client, text="点击搜索按钮"):
    session = client.session
    seq = session.ring.seq + 1
    session.media(HEADER.pack(1, 0.2, seq) + jpeg())
    await client.receive("input.text.append", text=text)
    await asyncio.sleep(0)
    assert session.can_steer() and not client.lines
    return seq


async def publish(client, seq, *elements, **flags):
    await client.receive(
        "ax.elements", table=f"table{seq}", frame_seq=seq, frame=[128, 96], elements=list(elements), **flags
    )


@pytest.mark.parametrize("kind", ["first", "full", "unchanged", "overtaken", "toggle"])
def test_late_table_rechecks_the_latest_frame_without_constructing_a_planner(tmp_path, monkeypatch, kind):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", elements=[FIND]) as client:
            no_key(client, monkeypatch)
            s = client.session
            if kind == "first":
                s.elements = ElementStore()
                s.capabilities.add("ax.elements")
            seq = await begin(client, "勾选通知" if kind == "toggle" else "点击搜索按钮")
            client.after = response
            if kind == "unchanged":
                await client.receive("ax.elements", table="table1", frame_seq=seq, frame=[128, 96], unchanged=True)
            elif kind == "toggle":
                await publish(client, seq, dict(CHECK, value="1"))
            else:
                if kind == "overtaken":
                    s.media(HEADER.pack(1, 0.3, seq + 1) + jpeg())
                    await publish(client, seq, FIND)
                    await asyncio.sleep(0)
                    assert not client.lines
                    seq += 1
                await publish(client, seq, dict(FIND, n=7))
            await s.job
            assert client.data("task.updated")[-1]["state"] == "done", client.data("error")
            if kind == "toggle":
                assert not client.lines
            else:
                assert client.lines == ["press #2" if kind == "unchanged" else "press #7"]
                assert client.commands[0]["frame_seq"] == seq

    asyncio.run(run())


@pytest.mark.parametrize("change", ["stop", "privacy", "target", "held", "empty", "truncated", "duplicate", "timeout"])
def test_late_table_never_authorizes_a_stale_or_ambiguous_click(tmp_path, monkeypatch, change):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", elements=[FIND]) as client:
            no_key(client, monkeypatch)
            s = client.session
            seq = await begin(client)
            if change == "stop":
                await client.receive("input.text.append", text="停止")
            elif change == "privacy":
                s.note_frames_held("privacy")
                s.note_frames_held(None)
                client.frame(FIND)
            elif change == "target":
                s.target_app = "Other"
            elif change == "held":
                s.state["held"] = ["cmd"]
            if change == "empty":
                await publish(client, seq)
            elif change != "timeout":
                items = [FIND, dict(FIND, n=3)] if change == "duplicate" else [FIND]
                await publish(client, seq, *items, truncated=change == "truncated")
            if change != "stop":
                async with asyncio.timeout(1):
                    await s.job
            assert not client.lines and not s.turn_busy()
            assert client.data("task.updated")[-1]["state"] == "stopped"
            if change in ("empty", "truncated", "duplicate", "timeout"):
                assert "OPENAI_API_KEY" in client.data("error")[-1]["message"]

    asyncio.run(run())


def test_correction_during_ax_read_preserves_the_revised_goal_for_planning(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            planner = FakeProvider(script=['done "收到"\n'])
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
            seq = await begin(client)
            await client.receive("input.text.append", text="改为只解释界面")
            await publish(client, seq, FIND)
            await client.session.job
            assert len(planner.calls) == 1 and "改为只解释界面" in planner.calls[0]["messages"][1].content
            assert client.lines == ['done "收到"']

    asyncio.run(run())


def test_pending_button_keeps_precedence_over_a_generic_tab_lookup(tmp_path, monkeypatch):
    async def run():
        async with tabs(tmp_path, monkeypatch) as client:
            client.session.target_app = "FixtureApp"
            client.session.capture_mode = "app"
            seq = await begin(client, "点击搜索")
            client.after = response
            client.reply = {"ok": True}
            await publish(client, seq, FIND)
            await client.session.job
            assert client.lines == ["press #2"] and not client.data("ax.query")

    asyncio.run(run())


def test_no_wait_for_unsafe_unrelated_or_already_resolved_requests(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            s = client.session
            assert not pending_control(s, "点击搜索按钮", "background")
            s.media(HEADER.pack(1, 0.2, 2) + jpeg())
            for text in ("打开 Chrome", "点击这里", "点击搜索然后返回", "勾选发送", "点击删除"):
                assert not pending_control(s, text, "background")
            assert not pending_control(s, "点击搜索按钮", "guide")
            s.elements = ElementStore()
            assert not pending_control(s, "点击搜索按钮", "background")

    asyncio.run(run())
