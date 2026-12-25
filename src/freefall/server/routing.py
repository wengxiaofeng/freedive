"""Match a first execution without consuming a task ID or posting input."""

from __future__ import annotations

from dataclasses import dataclass

from .. import instant
from ..tasks.routines import Routine, RoutineError
from ..tasks.skills import Skill
from . import browser, local_tabs, routines
from .local_controls import Control, PendingControl, pending_control


@dataclass(frozen=True, repr=False)
class LocalRoute:
    """Empty means plan normally. Only a generic tab can also await a button."""

    intent: instant.Intent | browser.BrowserPlan | None = None
    routine: Routine | None = None
    tab: local_tabs.Tab | None = None
    pending: PendingControl | None = None
    menu: instant.Intent | None = None

    @property
    def checking(self) -> bool:
        return self.tab is not None or self.pending is not None or self.menu is not None

    @property
    def needs_planner(self) -> bool:
        return self.intent is None and self.routine is None and not self.checking

    async def resolve(self, session, brain, task) -> LocalRoute:
        if self.pending is None:
            return self
        control = await self.pending.resolve(session, brain, task)
        if session.revisions.edited(task.id):
            # Nothing was sent. Never look up a tab from the superseded request.
            return LocalRoute()
        return _target(control, self.tab)


def _target(control: Control | None, tab: local_tabs.Tab | None) -> LocalRoute:
    """The same unique private button wins whether its AX table arrived early or late."""
    if tab and (tab.explicit or not control or control.steps[0].role not in ("button", "AXButton")):
        return LocalRoute(tab=tab)
    return LocalRoute(routine=control)


def match(session, text: str, mode: str, *, user: bool, provider, decider) -> LocalRoute:
    """Only called for new requests, including an explicitly confirmed watch action."""
    saved = routines.match(session.routines, text)
    if user and provider is None:
        if saved:
            if not session.private_capture or saved.target != session.target_app or mode == "guide":
                raise ValueError("share the routine's target app in an acting mode or dry-run")
            return LocalRoute(routine=saved)
        control = routines.control(session, text, mode)
        tab = local_tabs.match(session, text, mode) if decider is None else None
        if control or (tab and tab.explicit):
            return _target(control, tab)
        if decider is None:
            pending = pending_control(session, text, mode)
            if tab or pending:
                return LocalRoute(tab=tab, pending=pending)
    elif isinstance(saved, Skill):
        raise RoutineError("请在当前会话中直接调用本地技能。")

    if provider is not None:
        return LocalRoute()
    front = session.state.get("frontmost_app")
    app = session.target_app or (front if isinstance(front, str) else None)
    if user and decider is None:
        plan = browser.match(session, text, mode, app)
        if plan is not None:
            if plan.lines[0].startswith("press ") and session.checks_menu_shortcuts(mode):
                # A compound switch + refresh needs a fresh menu and observation
                # in the new tab. Do not assume the browser's default keys.
                return LocalRoute()
            return LocalRoute(intent=plan)
    intent = instant.match(
        text, last_scroll=session.last_scroll, now=session.clock.now(), platform=session.platform, app=app
    )
    if intent and intent.menu_action and session.checks_menu_shortcuts(mode):
        return LocalRoute(menu=intent) if "ax.shortcuts" in session.capabilities else LocalRoute()
    return LocalRoute(intent=intent)
