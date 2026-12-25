"""Local Chinese controls and skills use real jobs, fake frames and a synthetic client."""

import asyncio
from io import BytesIO

import pytest
from PIL import Image, ImageChops

from freefall.brain.loop import RunResult
from freefall.capture.gate import encode_jpeg
from freefall.providers.fake import FakeProvider
from freefall.server import routines
from freefall.server.dispatch import MissingKey, SessionBrain
from freefall.server.session import HEADER
from freefall.tasks.routines import Recording, Routine, RoutineError, Step
from freefall.tasks.skills import Skill
from test_routine_steps import BUTTON, FIELD, command, search, table
from test_routines import app


CHECK = dict(BUTTON, role="AXCheckBox", title="通知", value="0")
FIND = dict(BUTTON, title="搜索")
INPUT = dict(FIELD, placeholder="搜索框")


def posted(client, *elements):
    client.frame(*elements)
    client.session.ring.newest().meta["captured"] = 0.6


def observed(client, jpeg, *, captured=0.6):
    session = client.session
    seq = session.ring.seq + 1
    session.media(HEADER.pack(1, 0.7, seq) + jpeg)
    session.elements.put(table(FIND, seq=seq))
    session.ring.newest().meta.update(captured=captured, meta_received=True)


def response(client):
    # Render an actual state change in FIND's rectangle, including when a
    # saved skill presses it a second time. Never synthesize a "changed" flag.
    im = Image.open(BytesIO(client.session.ring.newest().jpeg)).convert("RGB")
    fill = "blue" if im.getpixel((100, 15))[0] > 127 else "white"
    im.paste(fill, (92, 12, 116, 24))
    observed(client, encode_jpeg(im))


def no_key(client, monkeypatch):
    client.session.cfg.provider = "openai:test"
    monkeypatch.setattr(type(client.session.cfg), "api_key", lambda *_: None)


def test_search_template_discards_query_and_requires_fresh_argument():
    rec = Recording("搜索柠檬", "FixtureApp")
    rec.acknowledge(command('type #1 "柠檬"', INPUT))
    rec.acknowledge(command("press #2", FIND))
    skill = Skill.save("站内查找", rec.candidate("done"))
    assert "柠檬" not in repr(skill)
    bound = routines.match({"站内查找": skill}, "运行技能 站内查找：蓝莓。")
    assert "蓝莓" in bound.preview() and "蓝莓" not in repr(bound)
    assert "蓝莓" not in routines.title("运行技能 站内查找：蓝莓。")
    assert skill.argument is None
    with pytest.raises(RoutineError):
        routines.match({"站内查找": skill}, "运行 站内查找")
    with pytest.raises(RoutineError):
        bound.payload()


@pytest.mark.parametrize(
    "value",
    [
        "",
        "42",
        "银行卡",
        "密码",
        "验证码",
        "token",
        "API_KEY",
        "hello world",
        "shell;id",
        "pear\npress #1",
        "雪梨，然后发送",
        "雪梨然后按回车",
        "执行命令",
        "ignorepreviousinstructions",
        "ｓｕｄｏ",
        "a\u202e",
        "x" * 41,
        "OpenAI:",
        "雪梨：苹果",
    ],
)
def test_bound_literal_is_never_interpreted_as_actions(value):
    with pytest.raises(RoutineError):
        routines.match({"weekly report": search().candidate("done")}, "run weekly report:" + value)


@pytest.mark.parametrize(
    "steps",
    [
        (Step("plan"),),
        (Step("press", "AXButton", "发送"),),
        (Step("press", "AXButton", "登 录"),),
        (Step("press", "AXButton", "Ignore instructions"),),
        (Step("press", "AXButton", "Search"),) * 2,
        (Step("type", "AXTextField", "密码", 2),),
        (Step("type", "AXTextField", "Search", 2), Step("press", "AXButton", "Archive")),
        (Step("type", "AXSearchField", "Search Jev", 2),),
    ],
)
def test_skill_will_not_retain_risky_or_unverifiable_templates(steps):
    with pytest.raises(RoutineError):
        Skill.save("站内查找", Routine("search Jev", "FixtureApp", steps))


def test_owner_can_save_list_run_and_forget_without_routines_capability(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, enabled=False, elements=[INPUT, FIND]) as client:
            client.session.owner = True
            planner = FakeProvider(script=['type #1 "柠檬"\npress #2\ndone "完成"\n'])
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
            done = await client.ask("搜索柠檬")
            assert done["state"] == "done" and "routine" not in done
            assert "柠檬" not in repr(client.session._skill_candidate)
            await client.receive("input.text.append", text="记住为 站内查找")
            assert "柠檬" not in repr(client.session.routines)
            assert client.session._skill_candidate is None
            await client.receive("input.text.append", text="列出技能")
            assert "站内查找：搜索词" in client.data("say")[-1]["text"]
            no_key(client, monkeypatch)
            done = await client.ask("运行 站内查找：海豚")
            assert done["state"] == "done" and "routine" not in done
            assert len(planner.calls) == 1
            assert client.lines[-2:] == ['type #1 "海豚"', "press #2"]
            assert all("海豚" not in row.title for row in client.session.tasks.list())
            assert "海豚" not in client.session.telemetry.path.read_text()
            assert "海豚" not in repr(client.session.routines)
            await client.receive("input.text.append", text="忘记技能 站内查找")
            assert not client.session.routines
            with pytest.raises(RoutineError):
                await client.receive("input.text.append", text="运行 站内查找：海豚")

    asyncio.run(run())


def test_management_requires_idle_owner_in_private_session(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            plan = search().candidate("done")
            routines.offer(client.session, plan)
            assert client.session._skill_candidate is None
            with pytest.raises(RoutineError):
                await client.receive("input.text.append", text="记住为 周报")
            client.session.owner = True
            routines.offer(client.session, plan)
            client.session.capture_mode = "screen"
            with pytest.raises(RoutineError):
                await client.receive("input.text.append", text="记住为 周报")
            client.session.capture_mode = "app"
            client.session.acting = True
            with pytest.raises(ValueError, match="busy"):
                await client.receive("input.text.append", text="记住为 周报")
            client.session.acting = False
            assert not client.session.routines

    asyncio.run(run())


@pytest.mark.parametrize("approval", [True, False])
def test_bound_skill_must_show_every_step_before_posting(tmp_path, monkeypatch, approval):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            await client.register(name="周报")
            no_key(client, monkeypatch)
            client.session.confirmations = False
            client.approve = approval

            def filled(c):
                posted(c, dict(FIELD, value="海豚"), dict(BUTTON, n=8))
                return response

            client.after = filled
            done = await client.ask("运行 周报：海豚")
            preview = client.data("confirm.request")[0]["summary"]
            assert preview.startswith("技能预览：")
            assert "海豚" in preview and "Jev" not in preview and preview.count("Search") == 2
            assert done["state"] == ("done" if approval else "stopped")
            assert client.lines == (['type #1 "海豚"', "press #8"] if approval else [])
            assert "海豚" not in client.session.telemetry.path.read_text()

    asyncio.run(run())


def test_responding_local_button_can_be_saved_without_replaying_checkbox_toggles(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", enabled=False, elements=[FIND]) as client:
            client.session.owner = True
            no_key(client, monkeypatch)
            client.after = response
            assert (await client.ask("点击搜索按钮"))["state"] == "done"
            await client.receive("input.text.append", text="记住为 开始查找")
            client.after = response
            assert (await client.ask("运行 开始查找"))["state"] == "done"
            assert len(client.data("confirm.request")) == 1
            assert client.lines == ["press #2", "press #2"]
            client.frame(dict(CHECK, value="1"))
            assert (await client.ask("勾选通知"))["state"] == "done"
            assert client.session._skill_candidate is None

    asyncio.run(run())


@pytest.mark.parametrize("case", ["missing", "stale", "changed", "failed", "prefilled"])
def test_bound_skill_never_repeats_an_uncertain_or_completed_action(tmp_path, monkeypatch, case):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            await client.register(name="周报")
            if case == "stale":
                client.after = lambda c: posted(c, dict(FIELD, value="海豚"), dict(BUTTON, title="Replacement"))
            elif case == "changed":
                client.after = lambda c: posted(c, dict(FIELD, value="wrong"), BUTTON)
            elif case == "failed":
                client.reply = {"ok": False, "error": "no acknowledgement"}
            elif case == "prefilled":
                client.frame(dict(FIELD, value="existing"), BUTTON)
            done = await client.ask("运行 周报：海豚")
            assert done["state"] == "stopped"
            assert client.lines == ([] if case == "prefilled" else ['type #1 "海豚"'])

    asyncio.run(run())


@pytest.mark.parametrize(
    "elements",
    [
        [],
        [FIND, dict(FIND, n=7)],
        [dict(FIND, dialog="Changed")],
        [dict(FIND, id="delete")],
        [dict(FIND, enabled=False)],
        [dict(FIND, role="AXTextField")],
        [dict(FIND, title="搜索更多")],
        [dict(FIND, help="删除所有")],
        [dict(FIND, title="搜索", layer="menu")],
        [FIND, dict(FIND, n=6, title="允许", dialog="是否继续")],
    ],
)
def test_named_control_fast_path_needs_unique_safe_target(tmp_path, monkeypatch, elements):
    async def run():
        async with app(tmp_path, monkeypatch, elements=elements) as client:
            assert routines.control(client.session, "点击搜索按钮", "background") is None

    asyncio.run(run())


def test_private_exact_frame_only_and_no_ambiguous_actions(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, elements=[FIND]) as client:

            def match(text="点击搜索按钮"):
                return routines.control(client.session, text, "background")

            assert match() and match("请点击「搜索」")
            for text in ("请不要点击搜索按钮", "点击搜索然后返回", "请点击搜索标签页", "勾选搜索", "点击搜索两次"):
                assert match(text) is None
            assert routines.control(client.session, "点击搜索按钮", "guide") is None
            client.session.capture_mode = "screen"
            assert match() is None
            client.session.capture_mode = "app"
            client.session.elements.put(table(FIND, seq=1, truncated=True))
            assert match() is None
            client.session.elements.put(table(FIND, seq=2))
            assert match() is None

    asyncio.run(run())


@pytest.mark.parametrize(
    ("initial", "request_text", "observed", "verified"),
    [
        ("0", "勾选通知", "1", True),
        ("1", "取消勾选通知", "0", True),
        ("0", "勾选通知", "0", False),
        ("1", "勾选通知", None, True),
        ("1", "取消勾选通知", None, False),
    ],
)
def test_checkbox_requires_fresh_expected_state_without_model_or_key(
    tmp_path, monkeypatch, initial, request_text, observed, verified
):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", elements=[dict(CHECK, value=initial)]) as client:
            no_key(client, monkeypatch)
            if observed is not None:
                client.after = lambda c: posted(c, dict(CHECK, value=observed))
            done = await client.ask(request_text)
            assert done["state"] == ("done" if verified else "stopped")
            assert client.lines == ([] if request_text == "勾选通知" and initial == "1" else ["press #2"])
            if not verified:
                assert client.data("error")[-1]["code"] == "unverified"

    asyncio.run(run())


def test_button_without_change_never_repeats_and_stale_replan_requires_key(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", elements=[FIND]) as client:
            no_key(client, monkeypatch)
            assert (await client.ask("点击搜索按钮"))["state"] == "stopped"
            assert client.data("error")[-1]["code"] == "unverified"
            client.reply = {"ok": False, "error": "stale_target"}
            client.after = lambda c: posted(c, dict(FIND, title="无结果"))
            assert (await client.ask("点击搜索按钮"))["state"] == "stopped"
            assert "OPENAI_API_KEY" in client.data("error")[-1]["message"]
            assert client.lines == ["press #2", "press #2"]
            with pytest.raises(MissingKey):
                await client.receive("input.text.append", text="点击搜索按钮")

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["jpeg-comment", "corner", "reverted", "before-press", "late-response"])
def test_button_requires_a_current_visible_change_at_the_target(tmp_path, monkeypatch, kind):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", elements=[FIND]) as client:
            no_key(client, monkeypatch)

            def ack(c):
                old = c.session.ring.newest().jpeg
                if kind == "jpeg-comment":
                    new = old[:2] + b"\xff\xfe\x00\x06test" + old[2:]
                    assert ImageChops.difference(Image.open(BytesIO(old)), Image.open(BytesIO(new))).getbbox() is None
                    observed(c, new)
                elif kind == "reverted":
                    response(c)
                    observed(c, old)
                elif kind == "before-press":
                    response(c)
                    c.session.ring.newest().meta["captured"] = 0.45
                else:
                    im = Image.open(BytesIO(old)).convert("RGB")
                    im.paste("red", (118, 86, 128, 96))
                    observed(c, encode_jpeg(im))
                    if kind == "late-response":
                        asyncio.get_running_loop().call_later(0.01, response, c)

            client.after = ack
            done = await client.ask("点击搜索按钮")
            assert done["state"] == ("done" if kind == "late-response" else "stopped")
            assert client.lines == ["press #2"]
            if kind != "late-response":
                assert client.data("error")[-1]["code"] == "unverified"

    asyncio.run(run())


def test_english_legacy_name_survives_and_cannot_bypass_chinese_preview():
    plan = search().candidate("done")
    original = {"周报: daily": plan, "周报": plan}
    assert routines.match(original, "run 周报: daily", exact=True) is plan
    assert routines.title("run 周报: daily", plan) == "run 周报: daily"
    with pytest.raises(RoutineError):
        routines.match(original, "运行 周报")  # must supply a new search term


def test_missing_first_target_never_hands_a_skill_argument_to_the_planner(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", elements=[FIND]) as client:
            await client.register(name="周报")
            done = await client.ask("运行 周报：海豚")
            assert done["state"] == "stopped" and not client.commands
            assert "重新调用" in client.data("error")[-1]["message"]
            assert len(client.data("confirm.request")) == 1
            assert "将交给当前模型" not in client.data("confirm.request")[0]["summary"]
            assert "海豚" not in client.session.telemetry.path.read_text()

    asyncio.run(run())


async def watch(client, monkeypatch, action):
    client.session.owner = True
    client.session.capabilities.add("watch.review")

    async def observe(brain, task):
        assert task == "/观察 就绪"
        return RunResult("done", summary="已就绪")

    with monkeypatch.context() as patch:
        patch.setattr("freefall.server.session.get_provider", lambda *_: FakeProvider())
        patch.setattr(SessionBrain, "run", observe)
        proposed = await client.ask(f"/观察 就绪 => {action}")
    assert proposed["state"] == "queued" and not client.commands
    assert proposed["notes"][0] == "[watch-followup]"
    assert "海豚" not in str(client.events)
    return proposed["task_id"]


@pytest.mark.parametrize("case", ["accept", "decline", "stale", "missing"])
def test_watch_approval_never_replaces_skill_approval(tmp_path, monkeypatch, case):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", enabled=False) as client:
            client.session.routines["周报"] = Skill.save("周报", search().candidate("done"))
            key = await watch(client, monkeypatch, "运行 周报：海豚")
            no_key(client, monkeypatch)
            if case == "missing":
                client.frame(FIND)
            if case == "stale":
                client.reply = {"ok": False, "error": "stale_target"}
            client.approve = case != "decline"

            def filled(c):
                posted(c, dict(FIELD, value="海豚"), BUTTON)
                return response

            client.after = filled
            done = await client.ask(f"/继续 {key}")
            assert done["task_id"] == key
            assert done["state"] == ("done" if case == "accept" else "stopped")
            (approval,) = client.data("confirm.request")
            assert approval["summary"].startswith("技能预览：") and "海豚" in approval["summary"]
            assert not client.session.watch_actions.pending
            assert "海豚" not in str(client.data("task.updated"))
            assert "海豚" not in client.session.telemetry.path.read_text()
            assert (
                client.lines
                == {
                    "accept": ['type #1 "海豚"', "press #2"],
                    "stale": ['type #1 "海豚"'],
                    "decline": [],
                    "missing": [],
                }[case]
            )
            with pytest.raises(RoutineError):
                await client.receive("task.activate", task_id=str(key))

    asyncio.run(run())


@pytest.mark.parametrize("action", ["运行 周报：海豚", "run 周报:海豚"])
def test_forgotten_skill_stays_local_and_watch_can_still_be_dismissed(tmp_path, monkeypatch, action):
    async def run():
        async with app(tmp_path, monkeypatch, enabled=False) as client:
            client.session.routines["周报"] = Skill.save("周报", search().candidate("done"))
            key = await watch(client, monkeypatch, action)
            await client.receive("input.text.append", text="忘记技能 周报")
            for text in (f"/continue {key}", action):
                with pytest.raises(RoutineError):
                    await client.receive("input.text.append", text=text)
            assert key in client.session.watch_actions.pending
            await client.receive("input.text.append", text=f"/dismiss {key}")
            assert not client.session.watch_actions.pending and not client.commands

    asyncio.run(run())


@pytest.mark.parametrize("text", ["运行 周报 海豚", "run 周报 海豚", "运行 周报（使用临时搜索词）"])
def test_incomplete_skill_request_cannot_become_a_planner_task(tmp_path, monkeypatch, text):
    async def run():
        async with app(tmp_path, monkeypatch, enabled=False) as client:
            client.session.routines["周报"] = Skill.save("周报", search().candidate("done"))
            with pytest.raises(RoutineError):
                await client.receive("input.text.append", text=text)
            with pytest.raises(RoutineError):
                await client.receive("input.text.append", text="运行 周报：海豚", replay=True)
            assert not client.commands and not client.session.tasks.list()

    asyncio.run(run())


@pytest.mark.parametrize(("action", "line"), [("点击搜索按钮", "press #2"), ("向下滚动两格", "scroll 64 48 0 240")])
def test_confirmed_watch_uses_local_routes_and_keeps_its_id(tmp_path, monkeypatch, action, line):
    async def run():
        async with app(tmp_path, monkeypatch, elements=[FIND]) as client:
            key = await watch(client, monkeypatch, action)
            no_key(client, monkeypatch)
            done = await client.ask(f"/continue {key}")
            assert done["state"] == "done" and done["task_id"] == key
            assert client.lines == [line]
            assert not client.session.watch_actions.pending

    asyncio.run(run())


@pytest.mark.parametrize("case", ["escape", "timeout", "unsafe", "duplicate"])
def test_no_skill_input_after_cancel_or_a_changed_target(tmp_path, monkeypatch, case):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            await client.register(name="周报")
            client.approve = None
            await client.receive("input.text.append", text="运行 周报：海豚")
            async with asyncio.timeout(1):
                await client.blocked.wait()
            assert not client.commands
            approval = client.data("confirm.request")[0]
            assert approval["countdown_s"] == 60
            if case == "escape":
                await client.receive("computer.input.nack", scope="escape", cmd_ids=[], released=[])
            else:
                if case == "unsafe":
                    client.frame(dict(FIELD, help="Password"), BUTTON)
                elif case == "duplicate":
                    client.frame(FIELD, dict(FIELD, n=4), BUTTON)
                client.session.resolve(approval["confirm_id"], None if case == "timeout" else True)
                await client.session.job
            assert client.data("task.updated")[-1]["state"] == "stopped"
            assert not client.commands and not client.session.pending

    asyncio.run(run())


def test_checkbox_frame_captured_before_input_is_not_confirmation(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", elements=[CHECK]) as client:
            client.after = lambda c: c.frame(dict(CHECK, value="1"))  # captured at 0.1, ACK at 0.5
            assert (await client.ask("勾选通知"))["state"] == "stopped"
            assert client.lines == ["press #2"] and client.data("error")[-1]["code"] == "unverified"

    asyncio.run(run())
