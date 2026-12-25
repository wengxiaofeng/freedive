"""Bounded detection of alternating plans which also revisit the same screens."""

import weakref
from collections import deque
from dataclasses import dataclass

from ..capture.keyframes import significant_change
from ..types import Frame


@dataclass(frozen=True)
class Cycle:
    period: int
    stop: bool


@dataclass(frozen=True)
class _Step:
    plan: int
    screen: int
    frame: weakref.ReferenceType[Frame]

    def same_screen(self, frame: Frame, fingerprint: int) -> bool:
        if self.screen == fingerprint:
            return True
        # Ignore a blinking cursor. Never extend the lifetime of a screenshot
        # or rely on one which cannot be decoded.
        old = self.frame()
        return old is not None and not significant_change(old, frame, 0.001, on_invalid=True)

    def repeated_by(self, new: "_Step") -> bool:
        if self.plan != new.plan:
            return False
        current = new.frame()
        return self.screen == new.screen or (current is not None and self.same_screen(current, new.screen))


def _screen(frame: Frame) -> int:
    layout = tuple(str(frame.meta.get(k)) for k in ("display", "scale", "region", "windows"))
    return hash((frame.width, frame.height, frame.jpeg, str(frame.display), layout))


class ActionCycles:
    """Leave one-step repeats to the existing typing and action guards.

    Compare outcomes as well as plans. Different pages that both require the
    same clicks are progress. Keep only process-local hashes and weak references.
    """

    def __init__(self):
        self._recent: deque[_Step] = deque(maxlen=7)
        self._context: tuple[int, object] | None = None
        self.period = 0

    def would_repeat(self, actions: list[str], frame: Frame | None, revision: int) -> bool:
        """After a warning, catch the next repeated plan before posting its last action."""
        return bool(
            self.period
            and frame is not None
            and self._context == (revision, frame.meta.get("hold_generation"))
            and self._recent[-self.period].plan == hash(tuple(actions))
            and self._recent[-1].same_screen(frame, _screen(frame))
        )

    def record(self, actions: list[str], frame: Frame | None, revision: int) -> Cycle | None:
        context = (revision, frame.meta.get("hold_generation")) if frame else None
        if context != self._context or frame is None:
            self._recent.clear()
            self._context = context
            self.period = 0
        if not actions or frame is None:
            return None
        self.period = 0
        self._recent.append(_Step(hash(tuple(actions)), _screen(frame), weakref.ref(frame)))
        steps = list(self._recent)
        for k in (2, 3):
            if len(steps) < k * 2 or len({s.plan for s in steps[-k:]}) == 1:
                continue

            if all(steps[i - k].repeated_by(steps[i]) for i in range(-k, 0)):
                self.period = k
                return Cycle(k, len(steps) > 2 * k and steps[-2 * k - 1].repeated_by(steps[-k - 1]))
        return None
