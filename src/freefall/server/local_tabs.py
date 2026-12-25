"""One explicitly named tab, resolved and verified by the connected app."""

from __future__ import annotations

import asyncio
import math
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace

from ..brain.loop import RunResult
from ..capture.ring import shows_after
from ..capture.targets import stale, wait_for_mapping
from ..commands import Command, parse_line, quote
from ..config import split_spec
from ..decide import DECIDERS
from ..instant import _ZH_APPS, _ZH_POLITE
from ..platforms import resolve_platform
from ..tasks.skills import plain_label
from .local_controls import _REQUEST

QUERY_TIMEOUT = 3.0
OPEN_WAIT = 5.0
# No delay on the common path. Leave room inside the five-second launch
# binding for an app that only exposes its sidebar after several seconds.
RECHECK_DELAYS = (0, 0.2, 0.5, 1.0, 1.5)
_OPEN_TAB = re.compile(
    r"(?:打开|启动)(?:一下)? *(?P<app>[\u4e00-\u9fff]{1,12}?) *(?:后 *)?(?:[，,。；;] *)?"
    r"(?:(?:然后|接着|再|并) *(?:[，,] *)?)?"
    r"(?:(?:(?:点击|单击)(?:一下)?|点一下|点开|切换到) *(?:(?P=app) *里(?:面)? *的 *)?"
    r"|打开 *(?P=app) *里(?:面)? *的 *)(?P<label>.+)"
)
_OTHER_STEP = re.compile(
    r"再|并|随后|接下来|之后|然后|同时|以及|和|或|后(?:返|查|发|按|点|去|看)|返回|切换|查看|不要|别|禁止|按钮|复选框|输入框"
)


@dataclass(frozen=True)
class Tab:
    label: str
    explicit: bool
    app: str | None = None


@dataclass
class TabAction:
    """One command on one run's WireSink. Never put the token in planner inputs."""

    command: Command
    seq: int
    current: Callable[[], bool]
    query_id: str | None = None
    cmd_id: str | None = None
    sent_seq: int = 0
    verified: bool = False

    def accepts(self, cmd: Command) -> bool:
        if self.cmd_id is not None or self.command.verb != ("click" if self.query_id else "open"):
            return False
        # The gate's _flagged() copies the command after user approval.
        # Permit that one extra flag only, with every other field intact.
        return cmd is self.command or (
            cmd.args.get("confirmed") is True
            and cmd == replace(self.command, args=self.command.args | {"confirmed": True})
        )

    def acknowledged(self, reply) -> bool:
        if (
            not isinstance(reply, dict)
            or reply.get("cmd_id") != self.cmd_id
            or reply.get("ok") is not True
            or reply.get("error")
        ):
            return False
        observed = reply.get("observed")
        if not isinstance(observed, dict):
            return False
        if "via" in observed and observed["via"] != ("ax-tab" if self.query_id else "workspace"):
            return False
        if self.query_id:
            return observed.get("tab_selected") == "1"
        at = reply.get("at")
        return observed.get("open") == "app" and type(at) in (int, float) and 0 <= at < math.inf


def _enabled(session):
    return (
        session.owner
        and not session.local
        and session.live is None
        and resolve_platform(session.platform) == "macos"
        and {"ax.query", "ax.tab"} <= session.capabilities
        and DECIDERS.get(split_spec(session.cfg.decider)[0]) == "local"
    )


def match(session, text: str, mode: str) -> Tab | None:
    if mode != "background" or not session.owner or session.local or session.live is not None:
        return None
    request = _ZH_POLITE.sub("", text.strip(), count=1).rstrip("。！!. ")
    app = None
    if request.startswith(("打开", "启动")):
        pair = _OPEN_TAB.fullmatch(request) if text.isprintable() and len(text) <= 100 else None
        if not pair or pair["app"] not in _ZH_APPS:
            return None
        app = pair["app"]
        request = "点击" + pair["label"]
    if not request.startswith(("点击", "单击")):
        return None
    explicit = app is not None or request.endswith("标签页")
    parsed = _REQUEST.fullmatch(request) if text.isprintable() and len(text) <= 100 else None
    if parsed:
        _, *labels, suffix = parsed.groups()
        label = next(s.strip() for s in labels if s)
        if (
            suffix in (None, "标签页")
            and plain_label(label)
            and not (app and _OTHER_STEP.search(label))
            and label not in {"这里", "这里一下", "此处", "标签页"}
            and not re.search(
                r"然后|接着|并且|不要|之后|再点|并点|如果|点击|单击|双击|打开|输入|回车|按下|"
                r"执行|运行|取消|再按|同时|(?:[一二两三四五六七八九十多]|\d+)次|"
                r"\b(?:then|and|click|press|type)\b",
                label,
                re.I,
            )
        ):
            return Tab(label, explicit, app) if explicit or _enabled(session) else None
    # A compound request that didn't match a single safe tab label belongs
    # to the usual planner, not to a partial open or a local tab failure.
    return Tab("", True) if explicit and not app else None


def _target(reply, label, frame):
    status = reply.get("tab_status")
    elements = reply.get("elements")
    if (
        status not in ("found", "selected")
        or not isinstance(elements, list)
        or len(elements) != 1
        or not isinstance(elements[0], dict)
    ):
        return None
    el = elements[0]
    if (
        set(el) != {"role", "label", "value", "x", "y", "w", "h"}
        or el.get("role") != "AXTab"
        or el.get("label") != label
        or el.get("value") != ("1" if status == "selected" else "0")
        or any(type(el.get(key)) is not int for key in ("x", "y", "w", "h"))
    ):
        return None
    x, y, w, h = (el[k] for k in ("x", "y", "w", "h"))
    if not (0 <= x < x + w <= frame.width and 0 <= y < y + h <= frame.height):
        return None
    cmd = parse_line(f"click {x + w // 2} {y + h // 2}", width=frame.width, height=frame.height)
    if isinstance(cmd, Command):
        return cmd, el
    return None


def _failed(message):
    return RunResult("unverified", error=message + "。未交给模型。")


async def _new_frame(brain, seq, current):
    """Only a new capture after open can authorize the app-bound query.

    Swift uses one client clock for open.at, captured and client_ts. The
    JPEG precedes its metadata. Without a capture timestamp also require
    receipt after the open acknowledgement on the server clock.
    """
    at, ack = brain._last_posted_client_t, brain._last_dispatch_t

    def fresh(frame):
        if frame.seq <= seq or frame.meta.get("client_ts", -1) <= at:
            return False
        if "captured" not in frame.meta and not frame.meta.get("meta_received"):
            return False
        return shows_after(frame, ack, at)

    while current():
        frame = brain.ring.newest()
        if fresh(frame):
            return frame
        # Do not reuse an earlier frame while metadata for the newest is pending.
        await brain.ring.wait_for(lambda f, newest=frame.seq: f.seq >= newest and fresh(f), 0.1)
    return None


async def _query(brain, tab, frame, current, opened):
    session = brain.executor.s
    extra = {"app": tab.app, "open_cmd_id": opened.cmd_id} if opened else {}
    seq = opened.sent_seq if opened else None
    for delay in RECHECK_DELAYS if opened else (0,):
        if delay:
            await asyncio.sleep(delay)
        if opened:
            frame = await _new_frame(brain, seq, current)
        if not current() or session.speech_frame(frame) is None:
            return _failed("任务或共享画面已改变，未点击")
        key = "ax_" + uuid.uuid4().hex
        expires = brain.clock.now() + QUERY_TIMEOUT
        reply = await session.request(
            key, "ax.query", QUERY_TIMEOUT, query_id=key, tab_label=tab.label, frame_seq=frame.seq, **extra
        )
        if not current() or brain.clock.now() >= expires:
            return _failed("任务或共享画面已改变，未点击")
        if not isinstance(reply, dict) or reply.get("query_id") != key:
            return _failed("未收到有效的标签页查询结果，未点击")
        if opened and reply.get("app") not in (None, tab.app):
            return _failed("标签页不属于指定应用，未点击")
        status = reply.get("tab_status")
        if status in ("missing", "found", "selected") and (
            reply.get("frame") != [frame.width, frame.height] or any(type(n) is not int for n in reply["frame"])
        ):
            return _failed("标签页查询与共享画面不匹配，未点击")
        if status == "ambiguous":
            return _failed("存在多个同名标签页，未点击")
        if status in ("missing", "unavailable") and reply.get("elements") == []:
            if opened:
                # Only these two read-only states can retry. No command has
                # been issued on the strength of a lookup at this point.
                seq = frame.seq
                continue
            if status == "missing":
                return _failed("没有找到同名标签页，未点击") if tab.explicit else None
        target = _target(reply, tab.label, frame)
        if target is None:
            return _failed("无法核对标签页，未点击")
        cmd, element = target
        await wait_for_mapping(brain.ring, frame)
        if not current() or brain.clock.now() >= expires:
            return _failed("任务或共享画面已改变，未点击")
        if stale(cmd, frame, brain.ring.newest(), brain.clock.now()):
            return _failed("标签页位置已变化，未点击")
        if status == "selected":
            return RunResult("done", f"「{tab.label}」已选中，无需点击。", commands=int(bool(opened)))
        action = TabAction(cmd, frame.seq, lambda end=expires: current() and brain.clock.now() < end, key)
        return frame, action, element
    return _failed("已打开应用，但未找到可核对的标签页，未点击")


async def execute(brain, task, tab: Tab) -> RunResult | None:
    """Only a definite miss on a generic single click may continue to the planner."""
    session = brain.executor.s
    if not tab.label:
        return _failed("请一次只指定一个安全的标签页名称")
    if not _enabled(session) or (tab.app and "ax.tab.open" not in session.capabilities):
        return _failed("当前会话不支持本地标签页检查")
    if tab.app and session.target_app and session.target_app != tab.app:
        return _failed("请求的应用与共享目标不一致，未打开")
    if brain.ring.newest() is None:
        await brain.ring.wait_first()
    frame = brain.ring.newest()
    opened = None
    front = session.state.get("frontmost_app")
    origin = session.speech_target(), session.capture_mode, session.target_app

    def current():
        return (
            frame is not None
            and session.speech_frame(frame) is frame
            and session.mode == "background"
            and session.current == task.id
            and session.can_steer()
            and session.revisions.goal(task) == task.title
            and _enabled(session)
            and (not tab.app or "ax.tab.open" in session.capabilities)
            and not brain._stopping()
            and not brain.speech_paused
            and not session.held
            and not session.state.get("held")
            and origin == (session.speech_target(), session.capture_mode, session.target_app)
            # A queued request may beat the first client.state. A named
            # background open uses Workspace's process binding, never the
            # foreground name (which may even be in another language).
            # A standalone click still depends on the original desktop.
            and (tab.app is not None or session.state.get("frontmost_app") == front)
        )

    if not current():
        return _failed("任务或共享画面不可用，未点击")
    brain.task = task.title
    with brain.acting():
        if tab.app:
            cmd = parse_line("open " + quote(tab.app))
            if not isinstance(cmd, Command) or cmd.verb != "open":
                return _failed("无法核对应用名称，未打开")
            opened = TabAction(cmd, frame.seq, current)
            await brain.dispatch_tab(opened, frame, 1)
            if not opened.verified or not current():
                return _failed("无法确认应用已打开，未点击")
        try:
            async with asyncio.timeout(OPEN_WAIT if opened else None):
                match = await _query(brain, tab, frame, current, opened)
        except TimeoutError:
            return _failed("已打开应用，但未能及时核对窗口和标签页，未点击")
        if match is None or isinstance(match, RunResult):
            return match
        frame, ticket, element = match
        index = 2 if opened else 1
        await brain.dispatch_tab(ticket, frame, index, element)
        if ticket.verified and current():
            return RunResult("done", f"已切换到「{tab.label}」标签页。", commands=index)
        if ticket.cmd_id is None:
            return _failed("点击已取消或未通过安全检查")
        return _failed("无法确认标签页已选中，未重复点击")
