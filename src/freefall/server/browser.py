"""Small, whole-request browser plans. Only a trusted Mac client can verify these."""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass, replace
from urllib.parse import urlencode

from ..commands import MAX_OPEN_CHARS, Command, parse_line, quote
from ..config import split_spec
from ..decide import DECIDERS
from ..instant import _ZH_POLITE
from ..open_links import instant_link, link_error
from ..platforms import resolve_platform
from ..safety.gate import fast_query_ok
from ..tasks.skills import plain_literal

_NAMES = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "谷歌浏览器": "chrome",
    "safari": "safari",
    "苹果浏览器": "safari",
    "safari浏览器": "safari",
    "edge": "edge",
    "microsoft edge": "edge",
    "微软浏览器": "edge",
    "firefox": "firefox",
    "火狐": "firefox",
    "火狐浏览器": "firefox",
    "brave": "brave",
    "brave browser": "brave",
    "浏览器": "default",
    "默认浏览器": "default",
}
_ENGINES = {
    "baidu": ("https://www.baidu.com/s", "wd"),
    "google": ("https://www.google.com/search", "q"),
    "bing": ("https://www.bing.com/search", "q"),
}
_ALIAS = {"百度": "baidu", "谷歌": "google", "必应": "bing"}
_BROWSER = "|".join(map(re.escape, sorted(_NAMES, key=len, reverse=True)))
_ENGINE = "|".join((*_ALIAS, *_ENGINES))
# Whitespace is never part of the next token. Consume it once rather than
# backtracking through all the optional clauses on a non-matching request.
_NEXT = r" *+[，,。]? *+(?:(?:然后|接着|再|并) *+)?"
_PREFIX = (
    rf"(?:(?:打开|启动|用|使用|在) *+(?P<browser>{_BROWSER}) *+"
    rf"(?:里|中|后)?{_NEXT})?"
)
# Fold "open <browser>, open <engine>, search <term>" into one URL.
# The middle clause can only name a known engine, never an arbitrary site.
_ENGINE_CLAUSE = rf"(?:(?:打开|在|用|使用)? *+(?P<engine>{_ENGINE}) *+(?:上|里)?{_NEXT})?"
# An empty term must stay empty. Never shorten 搜一下 to 搜 + 一下.
_QUERY = r"(?:搜索|搜一搜|搜) *+(?:一下 *+)?[:：]? *+(?P<term>.*)"
_SEARCH = re.compile(_PREFIX + _ENGINE_CLAUSE + _QUERY, re.I | re.ASCII)
_OPEN = re.compile(_PREFIX + r"(?:打开|访问|进入) *+(?P<url>\S+)", re.I | re.ASCII)
_SWITCH = re.compile(
    r"(?:切换到?|切到|转到)?(上|下)一?个?(?:标签页?|选项卡)[，,]?(?:然后|接着|并且|并|再)刷新(?:页面|网页)?"
)
_MORE = re.compile(
    # 并 can begin a word like 并发. Inside a query, treat it as a second clause.
    r"然后|之后|随后|接着|(?<!^)并|再|同时|以及|点击|点开|打开|关闭|刷新|切换|输入|返回|查看|选择|复制|粘贴|"
    r"发给|发到|截图|截屏|"
    r"发送|分享|提交|下载|上传|回车|按下|执行|运行|忽略|不要|别|如果|直到|帮我|搜索|总结|告诉我|"
    r"翻译|列出|列举|汇总|给我|转到|进入|访问|点一下|滚动|(?:后|完)[点按选读说发给把写打访看查翻切转存列去用将帮]|"
    r"第[一二两三四五六七八九十]+(?:条|个|项|页|篇|张)|"
    r"\b(?:then|and|or|open|send|click|press|run|type|ignore|password|secret|token|translate|summarize)\b",
    re.I | re.ASCII,
)
# A page search or a reference to local data isn't a literal web query.
_CONTEXT = re.compile(
    r"^(?:引擎|框|栏)|^(?:设置|记录|历史|选项|建议|偏好设置)(?:页|页面|面板|界面)?$|"
    r"本页|页内|站内|(?:当前|这|此|该)(?:个|张)?(?:网页|页|网站|窗口|站点)|(?:页面|网页)[上中里内]|"
    r"书签|收藏夹|历史记录|浏览记录|访问记录|标签页|选项卡|无痕|剪贴板|选中|"
    r"我的|我最近|本机|最近的文件|通讯录|联系人|以下内容|刚才的|"
    r"\b(?:bookmarks?|history|clipboard|this page|my files)\b|"
    r"^(?:一下|一搜|这个|那个|这里|那里|这段话|这些内容|上面|下面|一下吧)$|谢谢$",
    re.I | re.ASCII,
)


@dataclass(frozen=True)
class BrowserPlan:
    name: str
    lines: tuple[str, ...]
    receipts: tuple[str, ...]
    title: str | None = None
    kind = "browser"


def _web_search(found: re.Match[str]) -> tuple[str, str] | None:
    if not (found["browser"] or found["engine"]):
        return None  # "搜索天气" may mean a search inside the current app.
    term = found["term"].strip()
    if (term[:1], term[-1:]) in {("“", "”"), ("「", "」"), ('"', '"')}:
        term = term[1:-1].strip()
    if not plain_literal(term, 40) or not fast_query_ok(term):
        return None
    # Check spaced dictation and compatibility characters without
    # changing the literal the user asked to search for.
    normalized = unicodedata.normalize("NFKC", term)
    compact = re.sub(r"[ _-]", "", normalized)
    if any(_MORE.search(s) or _CONTEXT.search(s) for s in (normalized, compact)):
        return None
    engine = (found["engine"] or os.environ.get("FREEFALL_SEARCH_ENGINE", "baidu")).lower()
    engine = _ALIAS.get(engine, engine)
    if engine not in _ENGINES:
        return None
    base, param = _ENGINES[engine]
    return base + "?" + urlencode({param: term}), f"浏览器搜索（{engine}，{len(term)} 个字符）"


def parse(text: str, app: str | None = None) -> BrowserPlan | None:
    if not text.isprintable() or len(text) > 240:
        return None
    request = _ZH_POLITE.sub("", text.strip(), count=1).rstrip("。！ ")
    if re.fullmatch(r"(?:打开|启动) *(?:默认)?浏览器", request):
        return BrowserPlan("default", ('open "浏览器"',), ("app",))
    if switch := _SWITCH.fullmatch(request.replace(" ", "")):
        name = _NAMES.get(app.strip().lower()) if isinstance(app, str) else None
        if name and name != "default":
            first = "press control+tab" if switch[1] == "下" else "press control+shift+tab"
            return BrowserPlan(name, (first, "press cmd+r"), ("switched", "refresh_sent"))
        return None
    title = None
    if found := _SEARCH.fullmatch(request):
        search = _web_search(found)
        if search is None:
            return None
        url, title = search
    elif found := _OPEN.fullmatch(request):
        literal = found["url"]
        # Accept literal addresses only, never query-like text or a second clause.
        if not literal.isascii() or not re.fullmatch(r"[a-zA-Z0-9._~:/?#@!$&()*+,;=%-]+", literal):
            return None
        url = instant_link(literal)
        if not url or not url.lower().startswith(("https://", "http://")):
            return None
    else:
        return None
    if len(url) > MAX_OPEN_CHARS or link_error(url):
        return None
    return BrowserPlan(
        _NAMES.get((found["browser"] or "").lower(), "default"), ("open " + quote(url),), ("url",), title
    )


def match(session, text: str, mode: str, app: str | None) -> BrowserPlan | None:
    if (
        mode != "background"
        or not session.owner
        or session.local
        or session.live is not None
        or "browser.navigate" not in session.capabilities
        or resolve_platform(session.platform) != "macos"
        or DECIDERS.get(split_spec(session.cfg.decider)[0]) != "local"
    ):
        return None
    return parse(text, app)


class BrowserRun:
    """Check each reply before authorizing the next line. No retry after any input."""

    def __init__(self, session, plan: BrowserPlan, frame):
        self.session = session
        self.plan = plan
        self.frame = frame
        self.origin = session.speech_target(), session.target_app, session.capture_mode
        self.completed = 0
        self.previous = None
        self.sent = None

    def current(self) -> bool:
        s = self.session
        return (
            self.origin == (s.speech_target(), s.target_app, s.capture_mode)
            and s.current in s.user_tasks
            and s.owner
            and s.mode == "background"
            and s.live is None
            and not s.stopping
            and s.speech_frame(self.frame) is self.frame
            and "browser.navigate" in s.capabilities
        )

    def binding(self, cmd: Command, cmd_id: str):
        if self.sent or not self.current() or self.completed >= len(self.plan.lines):
            return None
        expected = parse_line(self.plan.lines[self.completed])
        if not isinstance(expected, Command):
            return None
        if cmd.args.get("confirmed") is True:
            expected = replace(expected, args=expected.args | {"confirmed": True})
        if expected != cmd:
            return None
        self.sent = cmd_id
        return {"name": self.plan.name, **({"after": self.previous} if self.previous else {})}

    def acknowledge(self, reply) -> bool:
        if not self.sent:
            return False
        observed = reply.get("observed")
        expected = self.plan.receipts[self.completed]
        if (
            not self.current()
            or reply.get("cmd_id") != self.sent
            or reply.get("error")
            or not isinstance(observed, dict)
            or observed.get("browser") != expected
            or observed.get("via") != ("workspace" if expected in ("url", "app") else "pid-events")
            or (expected in ("url", "app") and observed.get("open") != expected)
        ):
            return False
        self.previous, self.sent = self.sent, None
        self.completed += 1
        return True
