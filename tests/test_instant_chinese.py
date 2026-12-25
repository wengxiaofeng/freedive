"""The Chinese fast path only recognises a single, fully specified request."""

import asyncio

import pytest

from freefall import instant
from test_routines import app


@pytest.mark.parametrize(
    ("text", "planned"),
    [
        ("请帮我往下滚动三格。", "scroll 12 25 0 360"),
        ("向上滚二十一下", "scroll 12 25 0 -2520"),
        ("向下滚 ３ 行！", "scroll 12 25 0 120"),
        ("请向上滑一点点", "scroll 12 25 0 -120"),
        ("往上翻两页", "scroll 12 25 0 -340"),
        ("下一页", "scroll 12 25 0 170"),
        ("往下翻半屏", "scroll 12 25 0 120"),
        ("上一页", "scroll 12 25 0 -170"),
        ("麻烦你帮我切换到下一个标签页。", "press control+tab"),
        ("请，帮我切换上一个选项卡", "press control+shift+tab"),
        ("上个标签", "press control+shift+tab"),
        ("请刷新一下", "press cmd+r"),
        ("刷新页面，谢谢。", "press cmd+r"),
        ("打开新标签页", "press cmd+t"),
        ("打开查找栏", "press cmd+f"),
        ("后退", "press cmd+["),
        ("前进", "press cmd+]"),
        ("撤销上一步", "press cmd+z"),
        ("放大页面", "press cmd+="),
        ("按下 Ctrl＋Shift＋T", "press control+shift+t"),
        ("按回车键", "press return"),
        ("请帮我按一下空格", "press space"),
        ("请输入“你好，  世界！”", 'type "你好，  世界！"'),
        ("键入「ＡＢＣ」", 'type "ＡＢＣ"'),
        ("打开备忘录", 'open "备忘录"'),
        ("打开下载文件夹", 'open "Downloads"'),
        ("打开谷歌浏览器", 'open "Google Chrome"'),
        ("启动 Safari", 'open "Safari"'),
        ("打开 example.com", 'open "https://example.com"'),
        ("双击这里", "double 12 25"),
        ("点击此处", "click 12 25"),
        ("右键点击", "click 12 25 right"),
    ],
)
def test_single_local_action(text, planned):
    intent = instant.match(text, app="Safari", platform="macos")
    assert intent and instant.plan(intent, 320, 200, (12, 25)) == [planned]


@pytest.mark.parametrize(
    "text",
    [
        "请不要点这里",
        "不要打开备忘录",
        "别刷新",
        "打开备忘录再发邮件",
        "请打开 Safari and click",
        "先向下滚动三格然后点击",
        "向上滚动，直到看到按钮",
        "不要往下滚",
        "不要按回车键",
        "往下翻十一页",
        "往下滚动31格",
        "往上滚0次",
        "往下滚十十次",
        "上",
        "下",
        "一下",
        "按下回车并发送",
        "点击这里两次",
        "点击发送",
        "打开查找栏并输入",
        "输入你好",
        "输入一段回复",
        "输入“你好”并且发送",
        "输入“a”点击“确认”",
        "输入“a\nb”",
        "输入“a\tb”",
        "输入“abc\u202e”",
        "下一个标签页并刷新",
        "打开微信，发送消息",
        "再来一次",
        "继续滚动",
        "再多一点",
        "再翻一页",
        "请撤销吗？",
    ],
)
def test_ambiguous_never_becomes_an_instant_command(text):
    assert instant.match(text, app="Safari") is None


def test_platform_browser_and_repeat_context():
    for text in ("刷新页面", "页内查找", "返回上一页", "新建标签页", "打开查找栏", "前进"):
        assert instant.match(text, app="Mail") is None
        assert instant.match(text, app=None) is None
    assert instant.match("刷新页面", app="Chrome.exe", platform="windows").keys == ("control", "r")
    assert instant.match("缩小", platform="linux").keys == ("control", "-")
    assert instant.match("再来一次", last_scroll=(4, 0, 240), now=20) is None
    assert instant.match("再来一次", last_scroll=(4, 0, 240), now=2) is None
    again = instant.match("再多一点", last_scroll=(4, 0, -240), now=6)
    assert instant.plan(again, 320, 200) == ["scroll 160 100 0 -120"]
    page = instant.match("再翻一页", last_scroll=(4, 0, -240), now=6)
    assert instant.plan(page, 320, 200) == ["scroll 160 100 0 -170"]


def test_chinese_session_shortcuts_skip_planner_and_hide_literal(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            for text in ("向下滚动两格", "再多一点", "输入“蓝莓”"):
                assert (await client.ask(text))["state"] == "done"
            assert client.lines == ["scroll 64 48 0 240", "scroll 64 48 0 120", 'type "蓝莓"']
            assert all("蓝莓" not in row.title for row in client.session.tasks.list())
            assert "蓝莓" not in client.session.telemetry.path.read_text()

    asyncio.run(run())
