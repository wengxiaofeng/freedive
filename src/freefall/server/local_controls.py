"""Resolve deliberately named Chinese controls against a private app's latest AX table."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

from ..brain.loop import RunResult
from ..commands import element_dialog, element_name, element_names
from ..instant import _ZH_POLITE
from ..tasks.routines import Routine, Step
from ..tasks.skills import plain_label
from ..types import Frame

_TABLE_GRACE_S = 0.12
_PRESS = {"AXButton", "AXTab", "button", "tab"}
_TOGGLE = {"AXCheckBox", "checkbox"}
_VALUES = {
    "1": True,
    "0": False,
    "true": True,
    "false": False,
    "checked": True,
    "unchecked": False,
    "已选中": True,
    "未选中": False,
}
_REQUEST = re.compile(
    r"(点击|单击|点一下|勾选|取消勾选)\s*(?:「([^「」]+)」|“([^“”]+)”|\"([^\"]+)\"|([\w -]+?))\s*(按钮|复选框|标签页)?"
)


def safe_target(el: dict) -> bool:
    # Ignore IDs alone. A private AX title, label or placeholder must support
    # what the person actually named, and no risky alias may be hiding behind it.
    return bool(
        not element_dialog(el)
        and not el.get("layer")
        and el.get("enabled") is not False
        and any(el.get(k) for k in ("title", "label", "placeholder"))
        and all(plain_label(name, 80) for name in element_names(el))
    )


def _same_frame(frame, table) -> bool:
    return bool(
        frame
        and table
        and table.frame_seq == frame.seq
        and not table.truncated
        and table.fits(frame.width, frame.height)
    )


def clear_table(table):
    # A modal can leave controls of the underlying window in the AX table.
    return not table.truncated and not any(el.get("layer") or element_dialog(el) for el in table.elements.values())


def _unique(table, label, roles):
    matches = [el for el in table.elements.values() if el["role"] in roles and element_name(el) == label]
    if len(matches) == 1 and safe_target(matches[0]) and clear_table(table):
        return matches[0]
    return None


def typed_value(table, step, expected):
    """Check the exact, unique field again before a saved search can submit."""
    el = _unique(table, step.label, {step.role})
    return bool(el and el.get("value") == expected)


async def _wait_response(brain, before: Frame, *, check_table=None) -> bool:
    """Wait for fresh evidence, ignoring unrelated changes and expired frames.

    An explicit AX postcondition must succeed on its own. For a plain press
    without such a condition, require changed pixels at the actual target.
    """
    target = brain.last_click
    if check_table is None and target is None:
        return False
    seq = before.seq
    try:
        async with asyncio.timeout(brain.cfg.app_response_timeout_s):
            while not brain._stopping() and not brain._frames_held_now():
                frame = await brain.ring.wait_for(lambda f, seen=seq: f.seq > seen, timeout=0.1)
                if not frame:
                    continue
                frame = brain.ring.newest() or frame
                seq = frame.seq
                if check_table is None and frame.jpeg == before.jpeg:
                    continue
                await brain.ring.wait_metadata(frame, before)
                if check_table is not None:
                    table = await brain.elements.wait_for(seq, frame.width, frame.height)
                    if not _same_frame(frame, table):
                        continue
                if brain.frame_ready and not brain.frame_ready(before):
                    break
                if brain.ring.newest() is not frame or not brain.post_action_view(frame):
                    continue
                proved = check_table(table) if check_table is not None else target.changed(before, frame)
                if proved:
                    return True
    except TimeoutError:
        pass
    return False


async def verify_table(brain, before, check) -> bool:
    return await _wait_response(brain, before, check_table=check)


async def response_seen(brain, before) -> bool:
    return await _wait_response(brain, before)


@dataclass(frozen=True)
class Control(Routine):
    expected: bool | None = None

    def current(self, table):
        step = self.steps[0]
        el = _unique(table, step.label, _TOGGLE if self.expected is not None else _PRESS)
        return el if el and el["role"] == step.role else None

    async def verify(self, brain, before) -> RunResult:
        """Check a fresh post-action observation. Never post twice on uncertainty."""
        if self.expected is None:
            if await response_seen(brain, before):
                return RunResult("done", "控件已响应，画面发生变化。", commands=1, timings=brain.timings)
        else:

            def matches(table):
                el = self.current(table)
                return el and state(el) is self.expected

            if await verify_table(brain, before, matches):
                return RunResult("done", "已核对复选框状态。", commands=1, timings=brain.timings)
        if brain._stopping():
            return RunResult("stopped")
        return RunResult(
            "unverified", error="操作已发出，尚未看到预期变化，不自动重试。", commands=1, timings=brain.timings
        )


def state(el):
    return _VALUES.get(str(el.get("value", "")).strip().casefold())


def _request(session, text: str, mode: str):
    if (
        mode == "guide"
        or not session.private_capture
        or session.live is not None
        or session.guard_tripped()
        or session.frame_hold()
        or session.fresh_after is not None
        or not text.isprintable()
        or len(text) > 100
    ):
        return None
    match = _REQUEST.fullmatch(_ZH_POLITE.sub("", text.strip(), count=1).rstrip("。！!. "))
    if not match:
        return None
    verb, *labels, suffix = match.groups()
    label = next(s.strip() for s in labels if s)
    if (
        not plain_label(label)
        or label in {"这里", "此处"}
        or re.search(r"然后|接着|并且|不要|之后|再点|并点|如果|取消勾选", label)
    ):
        return None
    toggle = verb in {"勾选", "取消勾选"}
    if suffix and (suffix == "复选框") != toggle:
        return None
    return verb, label, suffix, toggle


def control(session, text: str, mode: str) -> Control | None:
    frame, table = session.ring.newest(), session.elements.latest
    if not _same_frame(frame, table) or not (request := _request(session, text, mode)):
        return None
    verb, label, suffix, toggle = request
    el = _unique(table, label, _TOGGLE if toggle else _PRESS)
    if not el or (toggle and state(el) is None):
        return None
    if suffix in ("按钮", "标签页") and (el["role"] in {"tab", "AXTab"}) != (suffix == "标签页"):
        return None
    return Control(text, session.target_app, (Step("press", el["role"], label),), (verb == "勾选") if toggle else None)


@dataclass(frozen=True)
class PendingControl:
    """Only wait inside the task job. The socket reader must keep accepting AX and Stop."""

    frame: Frame
    target: str
    mode: str

    async def resolve(self, session, brain, task) -> Control | None:
        def current():
            if (
                not session.can_steer()
                or session.current != task.id
                or not session.private_capture
                or session.target_app != self.target
                or session.mode != self.mode
                or session.speech_frame(self.frame) is None
                or session.held
                or session.state.get("held")
                or brain._stopping()
                or brain.speech_paused
            ):
                raise ValueError("任务或共享画面已改变，未操作控件。")
            return session.revisions.goal(task) == task.title

        # One shared deadline even if a fresh JPEG beats its table again.
        try:
            async with asyncio.timeout(_TABLE_GRACE_S):
                while current():
                    frame, table = session.ring.newest(), session.elements.latest
                    if not frame or (table is not None and table.frame_seq >= frame.seq):
                        return control(session, task.title, self.mode)
                    if table is None:
                        # wait_for() intentionally skips a client's very first table.
                        await session.elements.next_table(None)
                    else:
                        await session.elements.wait_for(frame.seq, frame.width, frame.height)
        except TimeoutError:
            current()  # Check for a stop or a privacy hold before handing off.
        return None


def pending_control(session, text: str, mode: str) -> PendingControl | None:
    """Never delay unrelated requests or retry an already received, unsafe table."""
    if not session.private_capture or not (session.elements.received or "ax.elements" in session.capabilities):
        return None
    frame, table = session.ring.newest(), session.elements.latest
    if not frame or (table is not None and table.frame_seq >= frame.seq) or not _request(session, text, mode):
        return None
    return PendingControl(frame, session.target_app, mode)
