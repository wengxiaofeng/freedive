"""Evidence for checking a planner's premature completion claim."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator

from ..capture.targets import TargetArea
from ..commands import Command, command_element, element_name
from ..elements import ACTIONABLE

_AX_UNCERTAIN = "The app did not confirm the click."
_Hit = Callable[[int, int], dict | None]
_Box = tuple[int, int, int, int]


def _click_targets(
    cmd: Command, hit: _Hit | None, pointer: tuple[int, int] | None = None
) -> Iterator[tuple[_Box, int | None]]:
    """Compare a point and its AX control, including later renumbered or moved controls."""
    el = command_element(cmd)
    if cmd.verb in {"click", "double"} and (area := TargetArea.for_click(cmd)):
        yield area.box, None
        if hit and (control := hit(cmd.args["x"], cmd.args["y"])) and control.get("role") in ACTIONABLE:
            el = control
    if cmd.verb == "drag":
        x, y = cmd.args["x1"], cmd.args["y1"]
        yield (x, y, x + 1, y + 1), None
    if cmd.verb == "hold" and cmd.args.get("key") == "mouse" and pointer is not None:
        x, y = pointer
        yield (x, y, x + 1, y + 1), None
    if el:
        name = el.get("id") or element_name(el)
        key = hash((el["role"], name)) if name else None
        x, y = el["x"], el["y"]
        yield (x, y, x + el["w"], y + el["h"]), key


def _contains_center(box: _Box, other: _Box) -> bool:
    x, y, right, bottom = box
    a, b, c, d = other
    return x <= (a + c) // 2 < right and y <= (b + d) // 2 < bottom


def _action_key(cmd: Command) -> int:
    """Compare dispatched effects, never command spelling or model-grid coordinates.

    Process-local hashes avoid holding typed text, labels or AX values in the
    review. An AX table and its element numbers can change on every frame.
    """
    a = cmd.args
    if cmd.verb in {"click", "double"}:
        count = 2 if cmd.verb == "double" else a.get("count", 1)
        return hash(("click", a["x"], a["y"], a.get("button", "left"), count))
    if el := command_element(cmd):
        identity = (el["role"], el.get("id"), element_name(el), el.get("x"), el.get("y"), el.get("w"), el.get("h"))
        return hash((cmd.verb, identity, a.get("text")))
    if cmd.verb == "press":
        return hash(("press", tuple(a["keys"])))
    if cmd.verb in ("watch_until", "watch_notify"):
        # Field order, whitespace and waiting longer do not change the target.
        return hash((cmd.verb, json.dumps(a["condition"], sort_keys=True), a.get("start_action", "none")))
    return hash((cmd.verb, tuple(sorted((k, v) for k, v in a.items() if not k.startswith("_")))))


class CompletionReview:
    """Only the last turn that posted input can require a read-only check."""

    def __init__(self):
        self.pending: str | None = None
        self.replayed = False
        self.target: TargetArea | None = None
        self._turn = -1
        self._actions: set[int] = set()
        self._uncertain: set[tuple[_Box, int | None]] = set()

    def corrected(self) -> None:
        """Only an explicit change of request releases an unconfirmed target."""
        self.pending = None
        self._uncertain.clear()

    def unconfirmed_click(self, cmd: Command, turn: int, hit: _Hit | None = None) -> None:
        self.posted(cmd, turn)
        self.pending = _AX_UNCERTAIN
        self._uncertain.update(_click_targets(cmd, hit))

    def posted(self, cmd: Command, turn: int) -> None:
        if turn != self._turn:
            self._actions.clear()
            self._turn = turn
        self._actions.add(_action_key(cmd))
        self.target = TargetArea.for_click(cmd)

    def blocks_uncertain(self, cmd: Command, hit: _Hit | None = None, pointer: tuple[int, int] | None = None) -> bool:
        # Checking done concerns only the last batch. AX timeouts are different:
        # a key or scroll before the same click must not unlock a replay.
        if not self._uncertain:
            return False
        for box, key in _click_targets(cmd, hit, pointer):
            for prior, identity in self._uncertain:
                if (
                    (key is not None and key == identity)
                    or _contains_center(prior, box)
                    or _contains_center(box, prior)
                ):
                    self.pending = _AX_UNCERTAIN
                    self.replayed = True
                    return True
        return False

    def blocks(
        self, cmd: Command, *, sent: bool, hit: _Hit | None = None, pointer: tuple[int, int] | None = None
    ) -> bool:
        if self.blocks_uncertain(cmd, hit, pointer):
            return True
        if self.pending is None:
            return False
        if sent or _action_key(cmd) in self._actions:
            self.replayed = True
            return True
        self.pending = None  # a different action can repair an incomplete task
        return False
