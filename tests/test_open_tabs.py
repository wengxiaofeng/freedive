"""Private two-step tab navigation with synthetic captures and a real safety gate."""

import asyncio

import pytest

from freefall.providers.fake import FakeProvider
from freefall.safety.gate import Verdict
from freefall.server import local_tabs
from freefall.server.session import HEADER
from test_local_tabs import tabs
from test_protocol_spec import jpeg


def picture(app, *, captured=0.6, ts=0.7, metadata=True):
    s = app.session
    s.media(HEADER.pack(1, ts, s.ring.seq + 1) + jpeg())
    if metadata:
        f = s.ring.newest()
        f.meta["meta_received"] = True
        if captured is not None:
            f.meta["captured"] = captured
        s.ring.notify()


def ready(app):
    app.session.capabilities.add("ax.tab.open")
    app.reply = {"ok": True, "observed": {"open": "app", "via": "workspace"}}
    app.after = picture


async def retry(app, status):
    previous = app.data("ax.query")[-1]
    app.queried.clear()
    await app.receive("ax.result", query_id=previous["query_id"], frame=[128, 96], tab_status=status, elements=[])
    picture(app, ts=0.8, captured=0.75)
    await asyncio.wait_for(app.queried.wait(), 1)
    return app.data("ax.query")[-1]


@pytest.mark.parametrize(
    "text",
    [
        "打开飞书，点击字节圈。",
        "打开飞书，打开飞书里面的字节圈",
        "请打开 飞书 , 然后 单击「字节圈」标签页！",
        "打开飞书点击字节圈",
        "打开飞书然后点击字节圈",
        "打开飞书。点击字节圈。",
        "打开飞书，点一下字节圈",
        "启动飞书并点击字节圈",
        "打开飞书后，点击一下字节圈",
        "请帮我打开飞书，接着切换到「字节圈」标签页。",
        "打开飞书，再点开字节圈！",
        "打开一下飞书，点击飞书里的字节圈",
    ],
)
def test_open_and_click_bound_to_new_picture_and_same_app(tmp_path, monkeypatch, text):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            ready(app)
            query = await app.begin(text)
            assert app.lines == ['open "飞书"']
            assert query["app"] == "飞书" and query["open_cmd_id"] == app.commands[0]["cmd_id"]
            assert query["tab_label"] == "字节圈" and query["frame_seq"] == 3
            assert "tab_query_id" not in app.commands[0]
            app.reply = {"ok": True, "observed": {"tab_selected": "1", "via": "ax-tab"}}
            assert await app.finish() == "done", app.data("error")
            assert app.lines == ['open "飞书"', "click 32 41"]
            assert app.commands[1]["tab_query_id"] == query["query_id"]
            assert app.commands[1]["frame_seq"] == query["frame_seq"]
            assert len(app.data("computer.safety.finished")) == 2

    asyncio.run(run())


@pytest.mark.parametrize("last", ["selected", "missing", "unavailable", "ambiguous", "found"])
def test_open_rechecks_are_read_only_and_finite(tmp_path, monkeypatch, last):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            monkeypatch.setattr(local_tabs, "RECHECK_DELAYS", (0, 0, 0))
            ready(app)
            q1 = await app.begin("打开飞书，点击字节圈")
            q2 = await retry(app, "unavailable")
            q3 = await retry(app, "missing")
            queries = [q1, q2, q3]
            assert [q["frame_seq"] for q in queries] == [3, 4, 5]
            assert len({q["query_id"] for q in queries}) == 3
            assert {q["open_cmd_id"] for q in queries} == {app.commands[0]["cmd_id"]}
            # An ordinary ok without tab readback can't verify a click.
            state = await app.finish(last)
            assert state == ("done" if last == "selected" else "stopped")
            assert app.lines == (['open "飞书"', "click 32 41"] if last == "found" else ['open "飞书"'])
            assert len(app.data("ax.query")) == 3

    asyncio.run(run())


@pytest.mark.parametrize(
    "text",
    [
        "打开飞书，点击搜索按钮",
        "打开飞书，点击通知复选框",
        "打开飞书，点击字节圈并返回",
        "打开飞书，点击字节圈，然后点击搜索",
        "打开飞书，点击字节圈再查看帖子",
        "打开飞书，点击字节圈和消息",
        "打开飞书，但不要点击字节圈",
        "打开飞书但别点一下字节圈",
        "打开飞书，然后点击一下字节圈并输入你好",
        "打开飞书，点击删除",
        "不要打开飞书，点击字节圈",
        "打开飞书，打开微信里面的字节圈",
        "打开飞书",
        "打开未知应用，点击字节圈",
        "打开https://example.com，点击字节圈",
        "打开飞书，点击发送标签页",
    ],
)
def test_only_whole_safe_compound_commands_are_local(tmp_path, monkeypatch, text):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            ready(app)
            assert local_tabs.match(app.session, text, "background") is None

    asyncio.run(run())


@pytest.mark.parametrize(
    "text",
    [
        "打开飞书，点击搜索按钮",
        "打开飞书，点击通知复选框",
        "打开飞书，点击字节圈，然后返回",
        "打开一个新应用，点击收藏",
        "打开ExampleApp，点击收藏",
    ],
)
def test_non_tab_combinations_keep_normal_planning(tmp_path, monkeypatch, text):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            app.session.capabilities.add("ax.tab.open")
            app.session.cfg.provider = "local:mock"
            planner = FakeProvider(script=['say "Planning"\ndone "finished"\n'])
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
            await app.ask(text)
            assert len(planner.calls) == 1 and not app.data("ax.query")
            assert app.lines == ['say "Planning"', 'done "finished"']

    asyncio.run(run())


def test_another_recognized_app_resolves_a_new_label_at_runtime(tmp_path, monkeypatch):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            ready(app)
            query = await app.begin("打开钉钉，点击收藏")
            assert query["app"] == "钉钉" and query["tab_label"] == "收藏"
            app.reply = {"ok": True, "observed": {"tab_selected": "1", "via": "ax-tab"}}
            element = dict(role="AXTab", label="收藏", value="0", x=82, y=16, w=32, h=16)
            assert await app.finish(elements=[element]) == "done"
            assert app.lines == ['open "钉钉"', "click 98 24"]
            assert app.commands[-1]["tab_query_id"] == query["query_id"]

    asyncio.run(run())


def test_mismatched_app_cannot_click(tmp_path, monkeypatch):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            ready(app)
            await app.begin("打开飞书，点击字节圈")
            assert await app.finish(app="微信") == "stopped"
            assert app.lines == ['open "飞书"']

    asyncio.run(run())


@pytest.mark.parametrize("initial, later", [(None, "Freefall"), ("Finder", "Feishu"), ("Freefall", "Finder")])
def test_bound_background_launch_does_not_follow_the_frontmost_app(tmp_path, monkeypatch, initial, later):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            ready(app)
            if initial:
                await app.receive("client.state", frontmost_app=initial, held=[], pointer={"x": 1, "y": 1})

            def first_report(client):
                client.session.state["frontmost_app"] = later
                picture(client)

            app.after = first_report
            query = await app.begin("打开飞书，点击字节圈")
            assert query["app"] == "飞书" and query["open_cmd_id"] == app.commands[0]["cmd_id"]
            await app.receive("client.state", frontmost_app="Finder", held=[], pointer={"x": 1, "y": 1})
            app.reply = {"ok": True, "observed": {"tab_selected": "1", "via": "ax-tab"}}
            assert await app.finish() == "done"
            assert app.lines == ['open "飞书"', "click 32 41"]
            assert app.commands[-1]["tab_query_id"] == query["query_id"]

    asyncio.run(run())


def test_unbound_click_still_stops_if_frontmost_changes(tmp_path, monkeypatch):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            await app.receive("client.state", frontmost_app="飞书", held=[], pointer={"x": 1, "y": 1})
            await app.begin("点击字节圈")
            await app.receive("client.state", frontmost_app="Finder", held=[], pointer={"x": 1, "y": 1})
            assert await app.finish() == "stopped"
            assert not app.lines

    asyncio.run(run())


@pytest.mark.parametrize("stage", ["lookup", "gate", "send"])
@pytest.mark.parametrize("metadata", ["same", "changed", "missing", "interrupted"])
def test_frame_metadata_crossing_the_tab_check(tmp_path, monkeypatch, stage, metadata):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            ready(app)
            await app.begin("打开飞书，点击字节圈")
            s = app.session
            s.ring.newest().meta["scale"] = 2
            app.reply = {"ok": True, "observed": {"via": "ax-tab", "tab_selected": "1"}}
            pending = []

            async def complete():
                await asyncio.sleep(0)
                if metadata == "interrupted":
                    s.note_frames_held("private")
                    s.note_frames_held(None)
                await app.receive("media.frame.meta", seq=4, display=0, scale=1 if metadata == "changed" else 2)

            def partial():
                picture(app, metadata=False)
                if metadata != "missing":
                    pending.append(asyncio.create_task(complete()))

            if stage == "lookup":
                partial()
            elif stage == "gate":
                gate = s.planning.gate
                finalize = gate.finalize

                async def finishing(*args):
                    verdict = await finalize(*args)
                    partial()
                    return verdict

                monkeypatch.setattr(gate, "finalize", finishing)
            else:
                label = s.label

                async def sending(value):
                    await label(value)
                    if value == "Working":
                        partial()

                monkeypatch.setattr(s, "label", sending)
            state = await app.finish()
            await asyncio.gather(*pending)
            assert s.ring.seq == 4
            assert state == ("done" if metadata == "same" else "stopped"), app.data("error")
            assert app.lines == ['open "飞书"'] + (["click 32 41"] if metadata == "same" else [])

    asyncio.run(run())


@pytest.mark.parametrize(
    "change", ["refused", "missing_kind", "folder", "wrong_via", "no_capability", "wrong_target", "cloud", "held"]
)
def test_open_requires_a_local_app_receipt_and_opt_in(tmp_path, monkeypatch, change):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            ready(app)
            if change == "refused":
                app.reply = {"ok": False, "error": "open_not_found"}
            elif change == "missing_kind":
                app.reply = {"ok": True}
            elif change == "folder":
                app.reply["observed"]["open"] = "folder"
            elif change == "wrong_via":
                app.reply["observed"]["via"] = "pid-events"
            elif change == "no_capability":
                app.session.capabilities.discard("ax.tab.open")
            elif change == "wrong_target":
                app.session.target_app = "微信"
            elif change == "cloud":
                app.session.cfg.decider = "openai:test"
            else:
                app.session.note_frames_held("privacy")
            result = await app.ask("打开飞书，点击字节圈")
            assert result["state"] == "stopped" and not app.data("ax.query")
            assert app.lines == (
                ['open "飞书"'] if change in ("refused", "missing_kind", "folder", "wrong_via") else []
            )
            assert "未交给模型" in app.data("error")[-1]["message"]

    asyncio.run(run())


@pytest.mark.parametrize("change", ["old", "jpeg_only", "client_ts", "before_ack", "no_frame"])
def test_stale_or_unattributed_frames_never_start_the_query(tmp_path, monkeypatch, change):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            ready(app)
            monkeypatch.setattr(local_tabs, "OPEN_WAIT", 0.05)
            app.after = {
                "old": lambda a: picture(a, captured=0.4),
                "jpeg_only": lambda a: picture(a, metadata=False),
                "client_ts": lambda a: picture(a, ts=0.4, captured=None),
                "before_ack": lambda a: picture(a, captured=None),
                "no_frame": None,
            }[change]
            result = await app.ask("打开飞书，点击字节圈")
            assert result["state"] == "stopped"
            assert app.lines == ['open "飞书"'] and not app.data("ax.query")
            assert "及时核对" in app.data("error")[-1]["message"]

    asyncio.run(run())


@pytest.mark.parametrize("change", ["correct", "pause", "stop", "privacy", "newer", "metadata", "ambiguous"])
def test_launch_wait_cannot_cross_an_interruption(tmp_path, monkeypatch, change):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            ready(app)
            app.after = lambda client: picture(client, captured=0.4)
            s = app.session
            await app.receive("input.text.append", text="打开飞书，点击字节圈")
            async with asyncio.timeout(1):
                while not app.data("clock.report"):
                    await asyncio.sleep(0)
            assert not app.data("ax.query")
            if change == "correct":
                await app.receive("input.text.append", text="改点日历")
            elif change == "pause":
                s.planning.pause_for_speech()()
            elif change == "stop":
                await s.stop()
                assert not s.pending
            elif change == "privacy":
                s.note_frames_held("private")
                s.note_frames_held(None)
            picture(app, captured=None, metadata=False)
            await asyncio.sleep(0)
            assert not app.data("ax.query")
            meta = {"seq": s.ring.seq, "display": 0}
            if change != "metadata":
                meta["captured"] = 0.65
            await app.receive("media.frame.meta", **meta)
            if change in ("newer", "metadata", "ambiguous"):
                await asyncio.wait_for(app.queried.wait(), 1)
                assert app.data("ax.query")[0]["frame_seq"] == 4
                if change == "ambiguous":
                    assert await app.finish("ambiguous") == "stopped"
                    assert len(app.data("ax.query")) == 1
                else:
                    assert await app.finish("selected") == "done"
            elif change != "stop":
                await asyncio.wait_for(s.job, 1)
                assert not app.data("ax.query")
            assert app.lines == ['open "飞书"']

    asyncio.run(run())


def test_open_and_tab_both_pass_the_original_gate(tmp_path, monkeypatch):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            ready(app)

            async def deny(gate, cmd, frame, context, **plan):
                assert cmd.verb == "open"
                return Verdict("deny", "blocked")

            monkeypatch.setattr("freefall.server.dispatch.WireGate.assess", deny)
            result = await app.ask("打开飞书，点击字节圈")
            assert result["state"] == "stopped" and not app.lines and not app.data("ax.query")
            assert app.data("computer.safety.finished")[0]["outcome"] == "block"

    asyncio.run(run())


@pytest.mark.parametrize("text", ["点击字节圈", "打开飞书，点击字节圈"])
def test_wrong_click_transport_never_counts_as_selection(tmp_path, monkeypatch, text):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            ready(app)
            await app.begin(text)
            app.reply = {"ok": True, "observed": {"via": "pid-events", "tab_selected": "1"}}
            receive = app.receive

            async def untrusted(kind, **data):
                # Deliberately inject a reply violating the schema.
                if kind == "computer.command.results":
                    reply = data["results"][0]
                    app.session.resolve(reply["cmd_id"], reply)
                else:
                    await receive(kind, **data)

            monkeypatch.setattr(app, "receive", untrusted)
            assert await app.finish() == "stopped"
            assert app.lines.count("click 32 41") == 1 and not app.data("say")

    asyncio.run(run())
