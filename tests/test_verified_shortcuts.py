"""Planner-to-client shortcut checks over the local test socket. No native input."""

import asyncio

import pytest

from brain_host import as_brain_host
from freefall.brain.prompt import system_prompt
from freefall.commands import LineParser, Rejected, parse_line
from freefall.server.dispatch import RECOVERY_HINTS
from test_background_recovery import planner, refuse
from test_instant import frame
from test_server import ack, client, send, until

GO = 'press cmd+shift+g "前往文件夹"'
UNSAFE_TAIL = ['type "/tmp/example"', "press return", 'done "premature"']


def start(s):
    s.cfg.provider = "openrouter:test/planner"
    brain = s.brain(planning=True)
    brain.cfg.verify_done = False
    brain.cfg.early_done_threshold = None
    brain.cfg.app_response_timeout_s = 0.5
    return asyncio.create_task(brain.run("Choose the destination folder"))


async def command(ws, line):
    (cmd,) = (await until(ws, "computer.commands"))["cmds"]
    assert cmd["line"] == line
    return cmd


async def changed(ws):
    await ws.send(frame(18, "black", ts=2))
    await send(ws, "media.frame.meta", seq=18, display=7, captured=1.5)


@pytest.mark.parametrize("first", [[GO], ["press cmd+shift+g"], ["hold cmd", "press shift+g", "release cmd"]])
def test_unverified_shortcut_drops_the_batch_and_replans_with_a_click(monkeypatch, first):
    as_brain_host(monkeypatch, "macos")
    seen = []
    planner(monkeypatch, [first + UNSAFE_TAIL, ["click 10 10", 'done "used the sidebar"']], seen)

    async def run():
        async with client("background", platform="macos", capabilities=["ax.shortcut"]) as (ws, s):
            work = start(s)
            if first == [GO]:
                shortcut = await command(ws, "press cmd+shift+g")
                assert shortcut["shortcut_title"] == "前往文件夹" and shortcut["frame_seq"] == 17
                await refuse(ws, shortcut, "shortcut_unavailable")
            # Missing intent and split chords cannot even reach the wire.
            click = await command(ws, "click 10 10")
            assert len(seen) == 2 and "shortcut_title" not in click
            if first == [GO]:
                assert "shortcut_unavailable" in seen[1][1] and RECOVERY_HINTS["shortcut_unavailable"] in seen[1][1]
            await ack(ws, click)
            await changed(ws)
            await ack(ws, await command(ws, 'done "used the sidebar"'))
            result = await asyncio.wait_for(work, 3)
            assert result.status == "done" and [item[2] for item in s.acted] == ["click 10 10"]

    asyncio.run(run())


def test_key_delivery_alone_cannot_authorize_typing_or_completion(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    seen = []
    planner(monkeypatch, [[GO, *UNSAFE_TAIL], ['done "folder chooser appeared"']], seen)

    async def run():
        async with client("background", platform="macos", capabilities=["ax.shortcut"]) as (ws, s):
            work = start(s)
            shortcut = await command(ws, "press cmd+shift+g")
            assert shortcut["shortcut_title"] == "前往文件夹"
            await ack(ws, shortcut)
            await until(ws, "clock.report")
            await asyncio.sleep(0.05)
            assert len(seen) == 1 and not work.done()
            await changed(ws)
            done = await command(ws, 'done "folder chooser appeared"')
            assert done["frame_seq"] == 18 and len(seen) == 2
            await ack(ws, done)
            assert (await asyncio.wait_for(work, 3)).status == "done"
            assert [item[2] for item in s.acted] == ["press cmd+shift+g"]

    asyncio.run(run())


def test_verified_background_selection_can_still_be_replaced_in_one_turn(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    seen = []
    planner(monkeypatch, [["press cmd+a", 'type "fish.html"', 'done "renamed"']], seen)

    async def run():
        async with client("background", platform="macos", capabilities=["ax.shortcut"]) as (ws, s):
            work = start(s)
            select = await command(ws, "press cmd+a")
            assert select["shortcut_title"] == "Select All"
            await ack(ws, select)
            replace = await command(ws, 'type "fish.html"')
            assert replace["frame_seq"] == 17 and "shortcut_title" not in replace
            await ack(ws, replace)
            await ack(ws, await command(ws, 'done "renamed"'))
            assert (await asyncio.wait_for(work, 3)).status == "done" and len(seen) == 1

    asyncio.run(run())


@pytest.mark.parametrize("platform,capabilities", [("windows", ["ax.shortcut"]), ("macos", [])])
def test_menu_grammar_requires_an_opted_in_mac_client(monkeypatch, platform, capabilities):
    as_brain_host(monkeypatch, platform)

    async def run():
        async with client("background", platform=platform, capabilities=capabilities) as (_, s):
            assert not s.brain_config().menu_shortcuts

    asyncio.run(run())
    assert "exact menu title" not in system_prompt(platform=platform)
    assert isinstance(parse_line(GO), Rejected)


@pytest.mark.parametrize(
    "line", ['press cmd+s ""', 'press cmd+s " Save"', 'press cmd+a+s "Save"', 'press cmd+s "' + "s" * 101 + '"']
)
def test_invalid_binding_cannot_downgrade_to_a_raw_shortcut(line):
    (parsed,) = LineParser(menu_shortcuts=True).feed(line + "\n")
    assert isinstance(parsed, Rejected)


CAPS = ["ax.query", "ax.shortcut", "ax.shortcuts"]


async def menus(ws, bindings, seq=17):
    request = await until(ws, "ax.query")
    assert request == {"shortcuts": True, "frame_seq": seq, "query_id": request["query_id"]}
    await send(ws, "ax.result", query_id=request["query_id"], elements=[], shortcuts=bindings)


@pytest.mark.parametrize("mode", ["background", "drive"])
def test_first_observation_has_the_apps_actual_menu_then_forgets_it_on_a_sheet(monkeypatch, mode):
    as_brain_host(monkeypatch, "macos")
    seen = []
    planner(monkeypatch, [['press cmd+s "保存"', *UNSAFE_TAIL], ['done "checked the dialog"']], seen)

    async def run():
        async with client(mode, platform="macos", capabilities=CAPS, drive_consent=mode == "drive") as (ws, s):
            work = start(s)
            await menus(ws, {"cmd+s": "保存", "cmd+shift+g": "查找上一个", "cmd+shift+t": "制作纯文本"})
            save = await command(ws, "press cmd+s")
            assert save["shortcut_title"] == "保存"
            assert "查找上一个" in seen[0][1] and "查找上一个" not in seen[0][0]
            assert "制作纯文本" in seen[0][1]
            await ack(ws, save)
            await changed(ws)
            await menus(ws, {}, 18)
            await ack(ws, await command(ws, 'done "checked the dialog"'))
            assert (await work).status == "done"
            assert "查找上一个" not in seen[1][1] and "No current menu bindings" in seen[1][1]
            assert seen[0][0] == seen[1][0]

    asyncio.run(run())


def test_inferred_instant_action_uses_inventory_without_a_model(monkeypatch):
    as_brain_host(monkeypatch, "macos")

    async def run():
        async with client("background", platform="macos", capabilities=CAPS) as (ws, s):
            await send(ws, "input.text.append", text="放大页面")
            await menus(ws, {"cmd+=": "放大"})
            zoom = await command(ws, "press cmd+=")
            assert zoom["shortcut_title"] == "放大"
            await ack(ws, zoom)
            await changed(ws)
            await until(ws, "task.updated", state="done")
            assert not s.stopped

    asyncio.run(run())


def test_explicit_literal_keys_stay_literal(monkeypatch):
    as_brain_host(monkeypatch, "macos")

    async def run():
        async with client("background", platform="macos", capabilities=CAPS) as (ws, s):
            await send(ws, "input.text.append", text="press cmd+i")
            cmd = await command(ws, "press cmd+i")
            assert "shortcut_title" not in cmd
            await ack(ws, cmd)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_catalog_excludes_invalid_and_cross_request_data():
    from freefall.server.shortcuts import bindings

    reply = dict(query_id="a", elements=[], shortcuts={"cmd+s": "Save"})
    assert bindings(reply, "a") == reply["shortcuts"]
    assert bindings(reply, "b") is None
    for wrong in (
        {"app": "Finder"},
        {"elements": [{}]},
        {"shortcuts": {"cmd+s": "Save\npress return"}},
        {"shortcuts": {"cmd+s+g": "Save"}},
        {"shortcuts": {"s": "Save"}},
    ):
        assert bindings(reply | wrong, "a") is None
