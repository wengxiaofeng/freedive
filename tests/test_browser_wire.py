"""Browser shortcuts use the actual safety gate and only verified single-use replies."""

import asyncio

import pytest

from freefall.server import browser
from test_local_tabs import tabs

QUERY = "打开 Chrome 然后在百度搜索天气"
SEARCH = 'open "https://www.baidu.com/s?wd=%E5%A4%A9%E6%B0%94"'
SWITCH = "下一个标签页并刷新"


def receipt(kind):
    via = "workspace" if kind in ("app", "url") else "pid-events"
    observed = {"via": via, "browser": kind}
    if via == "workspace":
        observed["open"] = kind
    return {"ok": True, "observed": observed}


@pytest.mark.parametrize(
    ("text", "line", "name", "kind"),
    [
        (QUERY, SEARCH, "chrome", "url"),
        ("打开chrome，打开google，搜索codex", 'open "https://www.google.com/search?q=codex"', "chrome", "url"),
        ("用谷歌浏览器搜索天气", SEARCH, "chrome", "url"),
        ("打开浏览器，搜索天气", SEARCH, "default", "url"),
        ("打开浏览器", 'open "浏览器"', "default", "app"),
        ("用 Safari 打开 example.com", 'open "https://example.com"', "safari", "url"),
        ("打开 https://example.org", 'open "https://example.org"', "default", "url"),
    ],
)
def test_bound_launch_uncached_without_a_planner(tmp_path, monkeypatch, text, line, name, kind):
    async def run():
        monkeypatch.delenv("FREEFALL_SEARCH_ENGINE", raising=False)
        async with tabs(tmp_path, monkeypatch) as app:
            app.session.capabilities.add("browser.navigate")
            app.reply = receipt(kind)

            async def unnecessary_wait(*args, **kwargs):
                pytest.fail("a browser open must not wait for an AX element")

            monkeypatch.setattr(app.session.elements, "wait_for", unnecessary_wait)
            result = await app.ask(text)
            assert app.lines == [line]
            assert app.commands[0]["browser"] == {"name": name}
            assert result["state"] == "done", app.data("error")
            assert len(app.data("computer.safety.finished")) == 1
            for value in ("天气", "%E5%A4%A9", "codex", "q=codex"):
                assert value not in str(app.data("task.updated"))
                assert value not in app.session.telemetry.path.read_text()

    asyncio.run(run())


@pytest.mark.parametrize(
    "reply",
    [
        {"ok": True},
        {"ok": True, "observed": {"open": "url"}},
        receipt("app"),
        receipt("switched"),
        {"ok": False, "error": "browser_unverified"},
        {"ok": False, "error": "off_target_app"},
        {"ok": False, "error": "stale_target"},
    ],
)
def test_uncertain_or_refused_navigation_never_retried(tmp_path, monkeypatch, reply):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            app.session.capabilities.add("browser.navigate")
            app.reply = reply
            result = await app.ask(QUERY)
            assert app.lines == [SEARCH]
            assert result["state"] == "stopped"
            assert app.data("error")[-1]["code"] == "unverified"

    asyncio.run(run())


@pytest.mark.parametrize("outcome", ["done", "uncertain", "missing", "stale", "context_changed"])
def test_switch_and_refresh_needs_same_context_and_verified_switch(tmp_path, monkeypatch, outcome):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            app.session.capabilities.add("browser.navigate")
            app.session.state["frontmost_app"] = "Google Chrome"

            def second(client):
                client.reply = (
                    receipt("refresh_sent") if outcome == "done" else {"ok": False, "error": "browser_unavailable"}
                )

            def first(client):
                client.reply = receipt("switched")
                if outcome == "uncertain":
                    client.reply = {"ok": True}
                elif outcome == "missing":
                    client.reply = {"ok": False, "error": "browser_unavailable"}
                elif outcome == "context_changed":
                    client.session.target_app = "Other"
                return second

            app.after = first
            result = await app.ask(SWITCH)
            assert app.commands[0]["browser"] == {"name": "chrome"}
            if outcome in ("done", "stale"):
                assert app.lines == ["press control+tab", "press cmd+r"]
                assert app.commands[1]["browser"] == {"name": "chrome", "after": app.commands[0]["cmd_id"]}
                assert len(app.data("computer.safety.finished")) == 2
                if outcome == "stale":
                    assert "已切换" in app.data("error")[-1]["message"]
            else:
                assert app.lines == ["press control+tab"]
            assert result["state"] == ("done" if outcome == "done" else "stopped"), app.data("error")

    asyncio.run(run())


def test_only_local_owner_with_explicit_capability_and_no_live(tmp_path, monkeypatch):
    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            s = app.session

            def match(mode="background"):
                return browser.match(s, QUERY, mode, None)

            assert not match()
            s.capabilities.add("browser.navigate")
            assert match()
            for mode in ("guide", "drive", "dry-run"):
                assert not match(mode)
            for attr, value in (("owner", False), ("live", object()), ("platform", "windows"), ("local", True)):
                with monkeypatch.context() as m:
                    m.setattr(s, attr, value)
                    assert not match()
            s.cfg.decider = "fake"
            assert not match()

    asyncio.run(run())


@pytest.mark.parametrize("decision", ["deny", "approved", "declined", "changed"])
def test_one_browser_grant_is_bound_to_the_gated_line(tmp_path, monkeypatch, decision):
    from dataclasses import replace

    from freefall.safety.gate import Verdict
    from freefall.server.dispatch import WireGate, WireSink

    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            app.session.capabilities.add("browser.navigate")
            app.reply = receipt("url")
            app.approve = decision != "declined"
            execute = WireSink.execute

            async def gate(*args, **kwargs):
                if decision == "deny":
                    return Verdict("deny", "test denial")
                return Verdict("confirm", "test confirmation", force=True)

            async def intercept(sink, cmd, frame):
                assert cmd.args["confirmed"] is True
                if decision == "changed":
                    cmd = replace(cmd, args=cmd.args | {"text": "other"})
                return await execute(sink, cmd, frame)

            monkeypatch.setattr(WireGate, "assess", gate)
            monkeypatch.setattr(WireSink, "execute", intercept)
            result = await app.ask(QUERY, spoken=True)
            assert len(app.data("confirm.request")) == int(decision != "deny")
            if decision == "approved":
                assert result["state"] == "done"
                assert app.lines == [SEARCH]
                assert app.commands[0]["confirmed"] is True
            else:
                assert result["state"] == "stopped"
                assert not app.lines

    asyncio.run(run())


def test_navigation_binding_is_revoked_when_an_ack_is_cancelled(tmp_path, monkeypatch):
    from freefall.server.dispatch import WireSink

    async def run():
        async with tabs(tmp_path, monkeypatch) as app:
            app.session.capabilities.add("browser.navigate")
            app.reply = None
            captured = []
            execute = WireSink.execute

            async def intercept(sink, cmd, frame):
                captured.append(sink)
                return await execute(sink, cmd, frame)

            monkeypatch.setattr(WireSink, "execute", intercept)
            await app.receive("input.text.append", text=QUERY)
            await asyncio.wait_for(app.blocked.wait(), 1)
            (sink,) = captured
            assert isinstance(sink.navigation, browser.BrowserRun)
            await app.session.stop()
            assert sink.navigation is None
            assert app.lines == [SEARCH]

    asyncio.run(run())
