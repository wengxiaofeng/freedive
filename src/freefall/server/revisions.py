"""User revisions belong to a single interactive session, never to the task database."""

from __future__ import annotations

from ..brain.work import CORRECTION
from ..redact import redact
from ..tasks import Task
from ..typed_text import scrub


class TaskRevisions:
    """Preserve the actual user requests without promoting a model note to an instruction.

    Task titles also go to clients that persist them. Keep the revision text
    separate, including for a stopped task which can still be reactivated.
    """

    def __init__(self) -> None:
        self._edits: dict[int, list[str]] = {}

    def append(self, task_id: int, text: str) -> None:
        self._edits.setdefault(task_id, []).append(text.strip())

    def edited(self, task_id: int) -> bool:
        return task_id in self._edits

    def goal(self, task: Task, base_request: str | None = None) -> str:
        parts = [base_request if base_request is not None else task.title]
        for text in self._edits.get(task.id, ()):
            parts.append(CORRECTION + text)
        return "\n".join(parts)

    def history(self, task: Task, limit: int = 300) -> str:
        """Preserve the latest correction even if the initial request was long."""
        changes = self._edits.get(task.id)
        if not changes:
            return task.title[:limit]
        revisions = " → ".join(changes)
        title = task.title[: max(limit // 3, limit - len(revisions) - 3)]
        return title + " → " + revisions[-(limit - len(title) - 3) :]

    def public_text(self, task_id: int, value: str) -> str:
        """Remove verbatim echoes from task notes archived by the client."""
        changes = self._edits.get(task_id)
        if not changes:
            return value
        for text in sorted(changes, key=len, reverse=True):
            # An isolated "A" must not redact the first letter of "Account".
            if len(text) >= 3 or text == value.strip():
                value = value.replace(text, "[user correction]")
        return redact(scrub(value))

    def clear(self) -> None:
        self._edits.clear()
