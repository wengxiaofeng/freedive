"""One-shot user proposals after read-only observation, held only in this session."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .. import instant
from ..redact import MAX_SCAN, redact
from ..tasks import TaskStore
from ..typed_text import scrub
from . import routines

_COMMAND = re.compile(r"/(continue|继续|dismiss|取消)\s+#?([0-9]{1,20})", re.I)


@dataclass(frozen=True, repr=False)
class Proposal:
    action: str
    preview: str


def _preview(action: str) -> str | None:
    intent = instant.match(action)
    if intent and intent.kind == "type":
        action = instant.title(action, intent)
    else:
        # Bound terms appear only in the dedicated skill approval dialog.
        action = routines.title(action)
    text = scrub(action)
    # redact() limits its scan. Do not offer approval for a truncated action.
    return " ".join(redact(text).split()) if len(text) <= MAX_SCAN else None


class WatchActions:
    def __init__(self) -> None:
        self.pending: dict[int, Proposal] = {}
        # Retain the IDs so a repeat activation cannot run a placeholder title.
        self.issued: set[int] = set()

    def offer(self, session, source, action: str | None) -> str | None:
        if (
            not action
            or not session.owner
            or source.id not in session.user_tasks
            or session.live is not None
            or session.stopping
            or session.guard_tripped()
        ):
            return None
        # Add while the watch is still active. It must remain queued until
        # explicit user approval. Never derive an instruction from model output.
        active = session.tasks.active()
        if active is None or active.id != source.id:
            return None
        preview = _preview(action)
        if not preview:
            return (
                "后续操作太长，请单独提交。"
                if re.search(r"[\u4e00-\u9fff]", source.title)
                else "Follow-up too long to preview. Please submit it separately."
            )
        proposal = session.tasks.add(f"Watch #{source.id} · follow-up")
        self.pending[proposal.id] = Proposal(action, preview)
        self.issued.add(proposal.id)
        session.user_tasks.add(proposal.id)
        if re.search(r"[\u4e00-\u9fff]", source.title):
            return f"后续操作尚未执行。确认请输入 /继续 {proposal.id}，取消请输入 /取消 {proposal.id}。"
        return f"Follow-up pending. Confirm with /continue {proposal.id} or cancel with /dismiss {proposal.id}."

    def preview(self, task_id: int) -> list[str]:
        return ["[watch-followup]", self.pending[task_id].preview]

    def requested(self, session, task_id: int, user: bool) -> str | None:
        if task_id not in self.issued:
            return None
        if (
            not user
            or not session.owner
            or session.live is not None
            or session.guard_tripped()
            or task_id not in self.pending
            or session.tasks.get(task_id).status != "queued"
        ):
            raise ValueError("watch follow-up unavailable, already handled or not confirmed by the user")
        return self.pending[task_id].action

    async def command(self, session, text: str) -> bool:
        match = _COMMAND.fullmatch(text.strip())
        if match is None:
            return False
        session.idle()
        key = int(match[2])
        if not session.owner or key not in self.pending:
            raise ValueError("no pending watch follow-up with that id")
        if match[1].lower() in ("dismiss", "取消"):
            self.pending.pop(key)
            session.tasks.done(key)
            session.stopped.add(key)
            await session.publish_tasks()
        else:
            await session.start(session.tasks.get(key).title, key=key, user=True)
        return True


class SessionTasks(TaskStore):
    """Hide review-only transitions from planner and Live task commands."""

    def __init__(self, actions: WatchActions, next_id=None):
        super().__init__(next_id=next_id)
        self.actions = actions

    def activate(self, task_id):
        return None if task_id in self.actions.pending else super().activate(task_id)

    def done(self, task_id):
        return None if task_id in self.actions.pending else super().done(task_id)
