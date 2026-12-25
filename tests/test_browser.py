"""Whole-request browser plans, without any network or client calls."""

from urllib.parse import parse_qs, urlsplit

import pytest

from freefall.commands import Command, parse_line
from freefall.server.browser import parse


@pytest.mark.parametrize(
    "request_text,browser,engine,term",
    [
        ("打开浏览器，搜索天气", "default", "baidu", "天气"),
        ("用 Chrome 搜索天气", "chrome", "baidu", "天气"),
        ("打开 Chrome 然后在百度搜索天气", "chrome", "baidu", "天气"),
        ("打开chrome，打开google，搜索codex", "chrome", "google", "codex"),
        ("打开 Chrome, 打开 Google, 搜索 Codex", "chrome", "google", "Codex"),
        ("用 Chrome 在 Google 搜索 codex", "chrome", "google", "codex"),
        ("打开 Safari，然后打开必应，再搜索 Codex CLI", "safari", "bing", "Codex CLI"),
        ("打开谷歌，搜索 codec", "default", "google", "codec"),
        ("打开火狐，打开百度，搜索“并发编程”", "firefox", "baidu", "并发编程"),
        ("请帮我打开谷歌浏览器，然后搜索一下“北京天气”。", "chrome", "baidu", "北京天气"),
        ("在 Google Chrome 里用 Google 搜一搜「北京天气」", "chrome", "google", "北京天气"),
        ("使用 Microsoft Edge 在必应上搜索 Python guide", "edge", "bing", "Python guide"),
        ("用 Safari 在谷歌搜一下天气", "safari", "google", "天气"),
        ("在火狐浏览器中搜索：上海天气", "firefox", "baidu", "上海天气"),
        ("用 Brave 搜索 ＡＩ新闻", "brave", "baidu", "ＡＩ新闻"),
        ("百度搜索一下天气", "default", "baidu", "天气"),
    ],
)
def test_explicit_web_search_has_one_literal_query(monkeypatch, request_text, browser, engine, term):
    monkeypatch.delenv("FREEFALL_SEARCH_ENGINE", raising=False)
    plan = parse(request_text)
    assert plan and plan.name == browser and plan.receipts == ("url",)
    assert term not in plan.title
    (line,) = plan.lines
    command = parse_line(line)
    assert isinstance(command, Command) and command.verb == "open"
    url = urlsplit(command.args["text"])
    assert url.scheme == "https" and url.netloc == f"www.{engine}.com"
    assert url.path == ("/s" if engine == "baidu" else "/search")
    assert parse_qs(url.query) == {"wd" if engine == "baidu" else "q": [term]}


def test_only_supported_engines_are_used_and_an_explicit_choice_wins(monkeypatch):
    monkeypatch.setenv("FREEFALL_SEARCH_ENGINE", "必应")
    assert parse("用 Chrome 搜索天气") == parse("用 Chrome 在必应搜索天气")
    monkeypatch.setenv("FREEFALL_SEARCH_ENGINE", "https://example.org/")
    assert parse("用 Chrome 搜索天气") is None
    assert parse("用 Chrome 在百度搜索天气").lines[0].startswith('open "https://www.baidu.com/s?wd=')


def test_search_terms_do_not_relax_control_matching():
    from freefall.safety.gate import fast_name_ok
    from freefall.tasks.skills import plain_label

    assert parse("在 Google 搜索 Codex")
    assert not fast_name_ok("Codex") and not plain_label("Codex")


@pytest.mark.parametrize(
    "request_text",
    [
        "搜索天气",
        "用 Chrome 搜索",
        "用 Chrome 搜一下",
        "用 Chrome 搜一搜",
        "用 Chrome 搜索 一下",
        "在百度搜索一下",
        "打开浏览器，搜索「」",
        "用 Chrome 搜索天气后点第二个",
        "用 Chrome 搜索天气后列出前三条",
        "用 Chrome 搜索天气给我写个报告",
        "用 Chrome 搜索天气并翻译",
        "打开浏览器，搜索天气再打开结果",
        "用 Chrome 搜索天 气 后 选 第 二 条",
        "用 Chrome 搜索天气 ｔｈｅｎ open mail",
        "用 Chrome 搜索“天气”然后发送",
        "用 Chrome 搜索网页上的天气",
        "在 Chrome 搜索本页关键词",
        "在 Chrome 搜索当前页面的产品名",
        "在 Chrome 搜索框里的内容",
        "打开Chrome搜索引擎设置",
        "打开 Chrome 搜索历史",
        "打开 Chrome 搜索记录",
        "打开 Chrome 搜索设置",
        "打开Chrome搜索设置页面",
        "打开Chrome搜索历史面板",
        "打开Chrome搜索记录页",
        "打开chrome，打开google，搜索天气后截图",
        "打开chrome，打开google，搜索天气后截屏",
        "打开 Chrome，打开 Google，搜索 Codex 然后点击第一项",
        "打开 Chrome，打开谷歌，搜索天气并发给同事",
        "打开 Chrome，打开谷歌，搜索我的密码",
        "打开 Chrome，打开 Google，搜索 code",
        "用 Chrome 搜索 c o d e",
        "用 Chrome 搜索 passcode",
        "用 Chrome 搜索 pinCodeABC",
        "用 Chrome 搜索 CODEABCD",
        "用 Chrome 搜索 C O D E A B C D",
        "用 Chrome 搜索 Codex token",
        "用 Chrome 搜索 Codex验证码",
        "用 Chrome 搜索 Codex 123",
        "用 Chrome 搜索 api_key",
        "用 Chrome 搜索此页面",
        "用 Chrome 搜索在历史记录中",
        "用 Chrome 搜索收藏夹里的天气",
        "用 Chrome 搜索无痕模式的标签页",
        "用 Chrome 搜索上周的访问记录",
        "在 Chrome 搜索我的浏览记录",
        "用 Chrome 搜索剪贴板里的内容",
        "用 Chrome 搜索我的住址",
        "打开浏览器，搜索最近的文件",
        "用 Chrome 搜索以下内容",
        "用 Chrome 搜索账号密码",
        "用 Chrome 搜索 password",
        "用 Chrome 搜索 token",
        "用 Chrome 搜索天气&other=topic",
        "用 Chrome 搜索天气\n按回车",
        "用 Chrome 搜索天气\u202e",
        "用 Chrome 搜索" + "天" * 40,  # percent encoding exceeds MAX_OPEN_CHARS
        "用 FİREFOX 搜索天气",  # must never fall through to the default browser
        "不要打开浏览器",
        "请不要用 Chrome 搜索天气",
        "关闭当前标签页并刷新",
        "下一个标签页并刷新然后关闭",
        "用 Chrome 打开 javascript:alert(1)",
        "打开 https://user@example.org",
        "打开 https://example.org/%0a",
        "打开 https://example.org 然后访问 example.net",
        "用 Chrome" + " " * 220 + "请",
    ],
)
def test_unresolved_ambiguous_or_sensitive_request_is_not_sent_to_a_search_engine(request_text):
    assert parse(request_text, "Google Chrome") is None


@pytest.mark.parametrize(
    "request_text,browser,url",
    [
        ("打开 https://example.org", "default", "https://example.org"),
        ("打开 Chrome 并访问 example.com/docs?lang=zh", "chrome", "https://example.com/docs?lang=zh"),
        ("用 Firefox 打开 http://example.net:8080/path#top", "firefox", "http://example.net:8080/path#top"),
    ],
)
def test_browser_url_is_a_single_normal_open(request_text, browser, url):
    plan = parse(request_text)
    assert plan.name == browser and plan.receipts == ("url",)
    assert plan.lines == (f'open "{url}"',)


def test_default_browser_and_scoped_tab_switches():
    assert parse("打开浏览器") == parse("启动默认浏览器")
    assert parse("打开浏览器").receipts == ("app",)
    assert parse("下一个标签页并刷新") is None
    assert parse("下一个标签页并刷新", "Xcode") is None
    assert parse("下一个标签页并刷新", "Google Chrome").lines == ("press control+tab", "press cmd+r")
    plan = parse("请切换到上一个标签页，然后刷新页面", "Safari")
    assert plan.lines == ("press control+shift+tab", "press cmd+r")
    assert plan.receipts == ("switched", "refresh_sent")
