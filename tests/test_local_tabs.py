"""Frame-bound local tab clicks through the real session job, gate and wire sink."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from brain_host import as_brain_host

from freefall.providers.fake import FakeProvider
from freefall.safety.gate import Verdict
from freefall.server import local_tabs
from freefall.server.session import HEADER
from test_local_skills import FIND, response
from test_protocol_spec import errors, jpeg
from test_routines import App


class Tabs(App):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.session.owner = True
        self.session.cfg.decider = "local"
        self.reply = dict(ok=True, observed={"tab_selected": "1"})
        self.queried = asyncio.Event()

    async def send(self, message):
        await super().send(message)
        if self.events[-1]["type"] == "ax.query":
            self.queried.set()

    async def begin(self, text="点击字节圈"):
        await self.receive("input.text.append", text=text)
        await asyncio.wait_for(self.queried.wait(), 1)
        return self.data("ax.query")[-1]

    async def finish(self, status="found", **overrides):
        query = self.data("ax.query")[-1]
        elements = []
        if status in ("found", "selected"):
            elements.append(
                dict(
                    role="AXTab",
                    label=query["tab_label"],
                    value="1" if status == "selected" else "0",
                    x=12,
                    y=34,
                    w=41,
                    h=15,
                )
            )
        data = dict(query_id=query["query_id"], frame=[128, 96], elements=elements, tab_status=status)
        await self.receive("ax.result", **(data | overrides))
        await asyncio.wait_for(self.session.job, 2)
        return self.data("task.updated")[-1]["state"]


@asynccontextmanager
async def tabs(tmp_path, monkeypatch):
    as_brain_host(monkeypatch, "macos")

    def unexpected(*_):
        pytest.fail("local checks must not call a planner")

    monkeypatch.setattr("freefall.server.session.get_provider", unexpected)
    monkeypatch.setattr("freefall.safety.acting.lock_path", lambda: tmp_path / "acting.lock")
    client = Tabs(tmp_path)
    try:
        await client.session.create(
            dict(mode="background", modes=["background"], platform="macos", capabilities=["ax.tab", "ax.query"])
        )
        client.frame()
        client.frame()
        yield client
        for event in client.events:
            assert not errors(event), errors(event)
    finally:
        await client.session.close()


@pytest.mark.parametrize("text", ["点击字节圈", "请单击「字节圈」。", "点击字节圈标签页"])
def test_tab_clicked_only_after_acknowledged_selection(tmp_path, monkeypatch, text):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            query = await app.begin(text)
            assert query["tab_label"] == "字节圈" and query["frame_seq"] == 2
            assert not app.lines
            assert await app.finish() == "done", app.data("error")
            assert app.lines == ["click 32 41"]
            cmd = app.commands[0]
            assert cmd["target"] == {"x": 32, "y": 41, "display": 0}
            assert cmd["tab_query_id"] == query["query_id"] and cmd["frame_seq"] == 2
            assert app.data("computer.safety.finished")[0]["outcome"] == "allow"
            assert "字节圈" in app.data("say")[-1]["text"]
            assert not app.session.history

    asyncio.run(run())


@pytest.mark.parametrize("status", ["selected", "missing", "ambiguous", "unavailable"])
def test_explicit_tab_stays_local(tmp_path, monkeypatch, status):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            await app.begin("点击字节圈标签页")
            state = await app.finish(status)
            assert not app.lines
            if status == "selected":
                assert state == "done" and "已选中" in app.data("say")[-1]["text"]
            else:
                assert state == "stopped" and "未交给模型" in app.data("error")[-1]["message"]

    asyncio.run(run())


@pytest.mark.parametrize(
    "reply",
    [
        {"ok": True},
        {"ok": False, "error": "ax_focus_failed"},
        {"ok": False, "error": "stale_target"},
        {"ok": False, "error": "secure_field"},
        {"ok": True, "observed": {"open": "app"}},
    ],
)
def test_unverified_click_never_retries(tmp_path, monkeypatch, reply):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            app.reply = reply
            await app.begin()
            assert await app.finish() == "stopped"
            assert app.lines == ["click 32 41"]
            assert "未重复点击" in app.data("error")[-1]["message"]
            assert not app.data("confirm.request")
            assert not app.data("say")

    asyncio.run(run())


def test_ordinary_safety_gate_still_has_the_last_word(tmp_path, monkeypatch):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            await app.begin()

            async def deny(cmd, frame, context, **plan):
                assert frame.seq == 2 and cmd.raw == "click 32 41"
                assert plan["targets"][-1]["label"] == "字节圈"
                return Verdict("deny", "unsafe")

            monkeypatch.setattr(app.session.planning.gate, "assess", deny)
            assert await app.finish() == "stopped"
            assert app.data("computer.safety.finished")[0]["outcome"] == "block"
            assert not app.lines

    asyncio.run(run())


@pytest.mark.parametrize("decision", ["approved", "declined", "expired", "modified"])
def test_confirmation_keeps_tab_command_and_expiration_bound(tmp_path, monkeypatch, decision):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            query = await app.begin()
            app.approve = decision != "declined"
            brain = app.session.planning

            async def confirm(*args, **kwargs):
                return Verdict("confirm", "test confirmation", force=True)

            execute = brain.executor.execute

            async def after_confirmation(cmd, frame):
                assert cmd.args["confirmed"] is True
                if decision == "expired":
                    brain.clock.t0_mono -= 3.1
                if decision == "modified":
                    cmd = replace(cmd, args=cmd.args | {"x": 40})
                return await execute(cmd, frame)

            monkeypatch.setattr(brain.gate, "assess", confirm)
            monkeypatch.setattr(brain.executor, "execute", after_confirmation)
            state = await app.finish()
            assert len(app.data("confirm.request")) == 1
            if decision == "approved":
                assert state == "done" and app.lines == ["click 32 41"]
                assert app.commands[0]["confirmed"] is True
                assert app.commands[0]["tab_query_id"] == query["query_id"]
            else:
                assert state == "stopped" and not app.lines

    asyncio.run(run())


@pytest.mark.parametrize("text", ["点击搜索", "点击搜索按钮"])
def test_private_named_button_keeps_its_element_command(tmp_path, monkeypatch, text):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            app.session.target_app = "FixtureApp"
            app.session.capture_mode = "app"
            app.frame(FIND)
            app.after = response
            app.reply = {"ok": True}
            assert (await app.ask(text))["state"] == "done"
            assert app.lines == ["press #2"]
            assert not app.data("ax.query") and "tab_query_id" not in app.commands[0]

    asyncio.run(run())


@pytest.mark.parametrize("change", ["correct", "held", "resume", "stale", "pause", "stop", "modifier", "late"])
def test_tab_query_cannot_cross_interrupt_or_frame_change(tmp_path, monkeypatch, change):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            query = await app.begin()
            s = app.session
            if change == "correct":
                await app.receive("input.text.append", text="改点日历")
            elif change in ("held", "resume"):
                s.note_frames_held("privacy")
                if change == "resume":
                    s.note_frames_held(None)
                    app.frame()
            elif change == "stale":
                s.media(HEADER.pack(1, 0.2, 3) + jpeg(color="black"))
            elif change == "pause":
                unpause = s.planning.pause_for_speech()
                unpause()
            elif change == "stop":
                await s.stop()
                assert query["query_id"] not in s.pending
                s.resolve(query["query_id"], {})
                assert not app.lines
                return
            elif change == "modifier":
                s.state["held"] = ["cmd"]
            elif change == "late":
                # A new instruction arrives during the last await before posting.
                label = s.label

                async def correct(value):
                    if value == "Working":
                        await s.user_request("等一下")
                    await label(value)

                monkeypatch.setattr(s, "label", correct)
            assert await app.finish() == "stopped"
            assert not app.lines and not app.data("say")

    asyncio.run(run())


def test_only_definite_generic_miss_returns_to_existing_planner(tmp_path, monkeypatch):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            app.session.cfg.provider = "local:mock"
            planner = FakeProvider(script=['say "No tab"\ndone "finished"\n'])
            await app.begin()
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
            await app.finish("missing")
            assert len(planner.calls) == 1
            assert app.lines == ['say "No tab"', 'done "finished"']
            assert all("tab_query_id" not in cmd for cmd in app.commands)

    asyncio.run(run())


@pytest.mark.parametrize("metadata", [{}, {"frame": [128, 95]}])
def test_generic_miss_requires_matching_frame_before_handoff(tmp_path, monkeypatch, metadata):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            app.session.cfg.provider = "local:mock"
            query = await app.begin()
            await app.receive("ax.result", query_id=query["query_id"], elements=[], tab_status="missing", **metadata)
            await asyncio.wait_for(app.session.job, 1)
            assert app.data("task.updated")[-1]["state"] == "stopped"
            assert "画面不匹配" in app.data("error")[-1]["message"]
            assert not app.lines

    asyncio.run(run())


@pytest.mark.parametrize("change", ["unsafe", "missing_cap", "cloud", "multi"])
def test_explicit_tabs_never_reroute_to_an_unsafe_action(tmp_path, monkeypatch, change):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            text = "点击字节圈标签页"
            if change == "unsafe":
                text = "点击删除标签页"
            if change == "multi":
                text = "点击搜索然后单击字节圈标签页"
            if change == "missing_cap":
                app.session.capabilities.remove("ax.tab")
            if change == "cloud":
                app.session.cfg.decider = "openai:gpt-6-luna"
            done = await app.ask(text)
            assert done["state"] == "stopped" and "未交给模型" in app.data("error")[-1]["message"]
            assert not app.data("ax.query") and not app.lines

    asyncio.run(run())


def test_generic_tab_opt_in_does_not_intercept_other_commands(tmp_path, monkeypatch):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            s = app.session
            for text in (
                "点击这里",
                "点击搜索按钮",
                "点击字节圈两次",
                "点击搜索然后单击日历",
                "双击字节圈",
                "点击发送",
            ):
                assert local_tabs.match(s, text, s.mode) is None
            assert local_tabs.match(s, "点击字节圈", "guide") is None
            s.owner = False
            assert local_tabs.match(s, "点击字节圈", s.mode) is None
            s.owner = True
            s.capabilities.remove("ax.query")
            assert local_tabs.match(s, "点击字节圈", s.mode) is None

    asyncio.run(run())


@pytest.mark.parametrize("change", ["wrong_label", "bad_rect", "missing_frame", "timeout", "mismatched_status"])
def test_untrusted_ax_data_stops_locally(tmp_path, monkeypatch, change):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            s = app.session
            q = await app.begin()
            element = dict(role="AXTab", label="字节圈", x=12, y=10, w=50, h=20, value="0")
            data = dict(query_id=q["query_id"], frame=[128, 96], elements=[element], tab_status="found")
            if change == "wrong_label":
                element["label"] = "字节"
            if change == "bad_rect":
                element["x"] = 123
            if change == "missing_frame":
                data.pop("frame")
            if change == "mismatched_status":
                data["tab_status"] = "selected"
            s.resolve(q["query_id"], None if change == "timeout" else data)
            await asyncio.wait_for(s.job, 1)
            assert app.data("task.updated")[-1]["state"] == "stopped"
            assert not app.lines and not app.data("say")
            assert not s.pending

    asyncio.run(run())
