"""Last-moment coordinate checks shared by the local and remote input paths."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageChops

from ..commands import COORD_VERBS, Command, command_element
from ..types import Frame
from .keyframes import mapping_changed
from .ring import META_GRACE_S, FrameRing

CONTACT = frozenset({"click", "double", "drag"})


async def wait_for_mapping(ring: FrameRing, reference: Frame) -> None:
    """Give an in-flight JPEG its own scale and region before comparing it.

    Never copy the reference mapping to the new frame. If metadata doesn't
    arrive in time, stale() still rejects an unknown or changed mapping.
    """
    if not reference.meta.get("meta_received") or not ("scale" in reference.meta or "region" in reference.meta):
        return
    latest = ring.newest()
    if latest is None or latest.seq <= reference.seq or latest.meta.get("meta_received"):
        return
    await ring.wait_for(lambda f: f.seq >= latest.seq and f.meta.get("meta_received"), META_GRACE_S)


def _patches(frame: Frame, boxes: list[tuple[int, int, int, int]]) -> list[Image.Image]:
    with Image.open(BytesIO(frame.jpeg), formats=["JPEG"]) as im:
        if im.size != (frame.width, frame.height) or im.width * im.height > 16_000_000:
            raise ValueError("bad frame geometry")
        return [
            im.crop((max(0, x), max(0, y), min(frame.width, right), min(frame.height, bottom))).convert("RGB")
            for x, y, right, bottom in boxes
        ]


def _around(x: int, y: int) -> tuple[int, int, int, int]:
    return x - 16, y - 16, x + 17, y + 17


def _changed(a: Image.Image, b: Image.Image) -> bool:
    # A tiny control can change inside a mostly static desktop. Ignore JPEG
    # noise but notice a short stroke, even for two colors of equal brightness.
    r, g, b = ImageChops.difference(a, b).split()
    hist = ImageChops.lighter(ImageChops.lighter(r, g), b).histogram()
    return sum(hist[32:]) >= 10 or sum(hist[16:]) >= 60


@dataclass(frozen=True)
class TargetArea:
    """The part of a screenshot that belongs to a click, without labels or pixels."""

    box: tuple[int, int, int, int]

    @classmethod
    def for_click(cls, cmd: Command) -> TargetArea | None:
        if cmd.verb in {"click", "double"}:
            return cls(_around(cmd.args["x"], cmd.args["y"]))
        if cmd.verb == "el_press" and (el := command_element(cmd)):
            x, y, w, h = (el.get(key) for key in ("x", "y", "w", "h"))
            if all(type(v) is int for v in (x, y, w, h)) and w > 0 and h > 0:
                return cls((x, y, x + w, y + h))
        return None

    def changed(self, before: Frame, after: Frame) -> bool | None:
        """Unknown geometry or invalid pixels cannot prove a click or a reversion."""
        if mapping_changed(before, after) or before.meta.get("hold_generation", 0) != after.meta.get(
            "hold_generation", 0
        ):
            return None
        if before.jpeg == after.jpeg:
            return False
        try:
            return _changed(_patches(before, [self.box])[0], _patches(after, [self.box])[0])
        except (OSError, ValueError, Image.DecompressionBombError):
            return None


def stale(cmd: Command, frame: Frame, latest: Frame | None, now: float) -> bool:
    """Recheck even a very young click. AX has its own client-side re-read.

    Inspect reads the original screenshot. Keep the age policy for non-contact
    commands such as pointing and scrolling. A drag depends on both endpoints.
    """
    verb = cmd.verb
    held_at = cmd.args.get("_hold_at") if verb == "hold" else None
    if (verb not in COORD_VERBS and held_at is None) or verb == "inspect" or latest is frame:
        return False
    if latest is None or mapping_changed(frame, latest):
        return True
    if frame.meta.get("hold_generation", 0) != latest.meta.get("hold_generation", 0):
        return True
    if frame.jpeg == latest.jpeg or (held_at is None and verb not in CONTACT and now - frame.t <= 1.5):
        return False
    a = cmd.args
    if held_at is not None:
        points = [held_at]
    elif "x1" in a:
        points = [(a["x1"], a["y1"]), (a["x2"], a["y2"])]
    else:
        points = [(a["x"], a["y"])]
    try:
        boxes = [_around(x, y) for x, y in points]
        return any(_changed(old, new) for old, new in zip(_patches(frame, boxes), _patches(latest, boxes)))
    except (OSError, ValueError, Image.DecompressionBombError):
        return True
