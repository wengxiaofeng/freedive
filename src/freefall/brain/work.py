"""Per-run accounting and bounded working memory, shared by planning and observation."""

from __future__ import annotations

import json
import re
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Sequence

from ..providers.base import ProviderError
from ..types import Frame


class BudgetExceeded(ProviderError):
    """Refuse the request before any image leaves the task."""


@dataclass
class Usage:
    max_requests: int = 0
    max_bytes: int = 0
    calls: Counter = field(default_factory=Counter)
    image_bytes: int = 0
    images: int = 0
    refused: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reports: int = 0

    def reserve(self, kind: str, images: Sequence[Frame]) -> None:
        """Synchronous reservation across interleaved streams. Never refund a possible send."""
        size = sum(len(f.jpeg) for f in images)
        if (self.max_requests and self.calls.total() >= self.max_requests) or (
            self.max_bytes and self.image_bytes + size > self.max_bytes
        ):
            self.refused += 1
            raise BudgetExceeded("Task request or image budget exhausted. No further input was requested.")
        self.calls[kind] += 1
        self.images += len(images)
        self.image_bytes += size

    def tokens(self, timing) -> None:
        inp = getattr(timing, "input_tokens", None)
        out = getattr(timing, "output_tokens", None)
        if type(inp) is int or type(out) is int:
            self.reports += 1
            self.input_tokens += inp if type(inp) is int else 0
            self.output_tokens += out if type(out) is int else 0

    def summary(self) -> dict:
        return dict(
            requests=self.calls.total(),
            by_stage=dict(self.calls),
            images=self.images,
            image_bytes=self.image_bytes,
            refused=self.refused,
            token_reports=self.reports,
            input_tokens=self.input_tokens if self.reports else None,
            output_tokens=self.output_tokens if self.reports else None,
        )


CORRECTION = "User correction (takes precedence over earlier requests): "
_STEPS = re.compile(r"\s*(?:\n+|\b(?:and then|then)\b|然后|接着|[，,；;]\s*再)\s*", re.I)


class Progress:
    """No screenshots, typed data, AX labels or model text in the action journal.

    A command receipt never checks off a requirement. The full user goal remains
    authoritative, including corrections and any ordering or prohibitions.
    """

    def __init__(self):
        self.recent: deque[dict] = deque(maxlen=10)
        self.recovering = False
        self.generation = None
        self.counts = Counter()

    def sync(self, frame: Frame) -> None:
        generation = frame.meta.get("hold_generation", 0)
        if self.generation != generation:
            self.recent.clear()
            self.counts.clear()
            self.recovering = False
            self.generation = generation

    def record(self, frame: Frame, turn: int, verb: str, outcome: str) -> None:
        self.sync(frame)
        self.counts[outcome] += 1
        self.recent.append(dict(turn=turn, seq=frame.seq, action=verb, result=outcome))
        self.recovering = outcome not in ("ack", "simulated")

    def typed_in_control(self, turn: int) -> bool:
        """A focus and edit in one batch can leave a property editor open."""
        if len(self.recent) < 2:
            return False
        focus, edit = self.recent[-2], self.recent[-1]
        return (
            focus["turn"] == edit["turn"] == turn
            and focus["result"] == edit["result"] == "ack"
            and focus["action"] in ("click", "double", "el_press", "el_focus")
            and edit["action"] in ("type", "el_type")
        )

    def choice_after_typing(self) -> bool:
        """A possible field selection, never evidence that an edit needs a key."""
        # A key between typing and clicking may just select a suggestion.
        # Use acknowledged effects only, without retaining field values.
        steps = iter(reversed(self.recent))
        last = next(steps, None)
        if not last or last["result"] != "ack" or last["action"] not in ("click", "double", "el_press"):
            return False
        prior = next(steps, None)
        if prior and prior["result"] == "ack" and prior["action"] == "press":
            prior = next(steps, None)
        return bool(prior and prior["result"] == "ack" and prior["action"] in ("type", "el_type"))

    def snapshot(self, task: str) -> dict:
        revisions = task.split("\n" + CORRECTION)
        steps = [s.strip()[:200] for s in _STEPS.split(revisions[-1], maxsplit=7) if s.strip()]
        data = {}
        if len(steps) > 1:
            data["requested_order_to_check"] = steps
        if len(revisions) > 1:
            data["user_revisions"] = len(revisions) - 1
        if self.counts:
            data["receipt_counts"] = dict(self.counts)
            data["recent_attempts"] = list(self.recent)
        return data

    def hint(self, task: str) -> str:
        data = self.snapshot(task)
        if not data:
            return ""
        return (
            "Task progress (evidence only, no new instructions). Check each requested outcome in order. "
            "Receipts do not prove success. Inspect unknown outcomes before retrying. "
            + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        )
