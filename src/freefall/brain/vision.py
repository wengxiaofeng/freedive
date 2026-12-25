"""Short-lived screen history for the current task."""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO
from typing import TYPE_CHECKING

from PIL import Image

from ..capture.gate import downscale, encode_jpeg
from ..capture.keyframes import change_thumbnail, layout_changed, mapping_changed, significant_change
from ..capture.targets import TargetArea
from ..types import Frame

if TYPE_CHECKING:
    from .loop import Brain


# Count both frames and bytes. Holding references to already masked JPEGs is
# cheap, and lets us resize only the few images we actually need to send.
MAX_FRAMES = 20
MAX_BYTES = 4 * 1024 * 1024
MAX_HISTORY_IMAGES = 4
PREVIEW_EDGE = 640
COLOR_GRID = (8, 5)
GRID_BYTES = COLOR_GRID[0] * COLOR_GRID[1] * 3


def _preview(frame: Frame) -> Frame | None:
    try:
        with Image.open(BytesIO(frame.jpeg), formats=["JPEG"]) as img:
            if img.size != (frame.width, frame.height) or img.width * img.height > 16_000_000:
                return None
            img.draft("RGB", (PREVIEW_EDGE, PREVIEW_EDGE))
            small = downscale(img, PREVIEW_EDGE)
            jpeg = encode_jpeg(small, quality=60)
            return replace(frame, jpeg=jpeg, width=small.width, height=small.height, label="past screen")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


class TaskVision:
    """Only frames seen during this run, never the session's previous work.

    The watcher keeps transient changes while the planner is busy.
    The same sequence IDs identify frames on the wire, in the task's bounded
    history, and in a planner's read-only recall request.
    """

    def __init__(self, brain: Brain):
        self.brain = brain
        self.frames: list[Frame] = []
        self._quiet: set[int] = set()
        self._colors: dict[int, bytes] = {}
        self._distances: dict[tuple[int, int], int] = {}
        self.seen = self.shown = -1
        self.current: Frame | None = None  # actual observation, including duplicate heartbeats
        self.first: int | None = None
        self.reference: int | None = None
        self.requested: int | None = None
        self.actions: dict[int, list[str]] = {}

    def clear(self) -> None:
        self.first = None
        self.current = None
        self.frames.clear()
        self._quiet.clear()
        self._colors.clear()
        self._distances.clear()
        self.actions.clear()
        self.reference = self.requested = None

    def _usable(self, frame: Frame) -> bool:
        b = self.brain
        return not (b.frames_held and b.frames_held()) and (b.frame_ready is None or b.frame_ready(frame))

    def _thumbnail(self, frame: Frame) -> Image.Image:
        image = change_thumbnail(frame)
        # Reuse the change detector's decode. Keep just 120 bytes per retained
        # screen, with enough spatial information to distinguish local changes.
        if frame.seq not in self._colors:
            self._colors[frame.seq] = image.resize(COLOR_GRID, Image.Resampling.BOX).tobytes()
        return image

    def _distance(self, a: Frame, b: Frame) -> int:
        if layout_changed(a, b):
            return GRID_BYTES * 255 + 1  # a new window matters even with unchanged pixels
        if a.jpeg == b.jpeg:
            return 0
        key = (min(a.seq, b.seq), max(a.seq, b.seq))
        if key not in self._distances:
            for f in (a, b):
                if f.seq not in self._colors:
                    try:
                        self._thumbnail(f)
                    except (OSError, ValueError, Image.DecompressionBombError):
                        self._colors[f.seq] = b""
            self._distances[key] = sum(abs(x - y) for x, y in zip(self._colors[a.seq], self._colors[b.seq]))
        return self._distances[key]

    def _sample(self, frames: list[Frame], count: int, current: Frame) -> list[Frame]:
        if len(frames) <= count:
            return frames
        # The ring also supplies duplicate heartbeats and oversized frames
        # which add() does not retain. Never key the cache by those IDs.
        anchor = next((f for f in reversed(self.frames) if f.seq <= current.seq and self._usable(f)), frames[-1])
        # Farthest-first sampling: the largest departure from the latest view
        # wins, then prefer states distinct from every view already selected.
        chosen = [anchor]

        def rank(f: Frame) -> tuple[int, int]:
            return min(self._distance(f, old) for old in chosen), min(abs(f.seq - old.seq) for old in chosen)

        while len(chosen) <= count:
            best = max(frames, key=rank)
            frames.remove(best)
            chosen.append(best)
        return chosen[1:]

    def _distinctness(self, frame: Frame) -> int:
        return min(self._distance(frame, other) for other in self.frames if other is not frame)

    def _near_duplicate(self, frame: Frame) -> bool:
        # Compare the previous view to its last distinct predecessor, so slow
        # changes accumulate. A recurring blink can reuse the earlier verdict.
        for old in reversed(self.frames[:-1]):
            if old.seq not in self._quiet:
                return self._usable(old) and not significant_change(
                    old, frame, self.brain.cfg.replan_min_area, on_invalid=True, preview=self._thumbnail
                )
            if old.jpeg == frame.jpeg and not layout_changed(old, frame) and self._usable(old):
                return True
        return False

    def add(self, frame: Frame) -> None:
        if frame.seq <= self.seen:
            return
        self.seen = frame.seq
        if not self._usable(frame):
            self.clear()
            return
        if self.frames:
            last = self.frames[-1]
            if last.meta.get("hold_generation", 0) != frame.meta.get("hold_generation", 0) or not self._usable(last):
                self.clear()
            elif last.jpeg == frame.jpeg:
                return
        if len(frame.jpeg) > MAX_BYTES:
            return
        # Classify at most one transition per arrival, before sampling or eviction.
        if len(self.frames) > 1:
            prior = self.frames[-1]
            if prior.seq not in (self.reference, self.shown, self.requested) and self._near_duplicate(prior):
                self._quiet.add(prior.seq)
        if self.first is None:
            self.first = frame.seq
        self.frames.append(frame)
        size = sum(len(f.jpeg) + GRID_BYTES for f in self.frames)
        # Keep the frame visible at speech onset and the last planned view
        # through a burst of changes. A hard byte cap still wins.
        while len(self.frames) > MAX_FRAMES or size > MAX_BYTES:
            choices = [f for f in self.frames[:-1] if f.seq not in (self.reference, self.shown, self.requested)]
            # Remove noise and already reported frames first. During sustained
            # movement discard one of the most similar pair, oldest on ties.
            disposable = [
                f for f in choices if f.seq < self.shown or (f.seq in self._quiet and f.seq not in self.actions)
            ]
            victim = disposable[0] if disposable else min(choices, key=self._distinctness, default=self.frames[0])
            self.frames.remove(victim)
            self._quiet.discard(victim.seq)
            self._colors.pop(victim.seq, None)
            self._distances = {k: v for k, v in self._distances.items() if victim.seq not in k}
            self.actions.pop(victim.seq, None)
            size -= len(victim.jpeg) + GRID_BYTES

    async def watch(self) -> None:
        while True:
            f = await self.brain.ring.wait_for(lambda frame, seen=self.seen: frame.seq > seen, timeout=1)
            if f is not None:
                self.add(f)
            elif self.brain._frames_held_now():
                self.clear()

    def presented(self, frame: Frame) -> None:
        self.current = frame
        self.shown = frame.seq
        self.requested = None
        if not self.brain.speech_paused and self.reference is not None and self.reference <= frame.seq:
            self.reference = None

    def reverted(self, seq: int, latest: Frame, target: TargetArea | None) -> bool:
        """The effect seen by the planner disappeared while it was answering.

        A banner may change independently of a selection. Only consider a
        target reversion if the planner actually saw a change at that target.
        """
        shown = self.current
        if shown is None or latest.seq <= shown.seq or latest.jpeg == shown.jpeg:
            return False
        prior = next((f for f in reversed(self.frames) if f.seq <= seq), None)
        if prior is None or mapping_changed(prior, latest):
            return False
        if latest.jpeg == prior.jpeg:
            return True
        return bool(
            target is not None and target.changed(prior, shown) is True and target.changed(prior, latest) is False
        )

    def mark(self, frame: Frame, verb: str) -> None:
        """Remember only successful action names, never typed content or labels."""
        if self.frames and self._usable(frame):
            prior = next((f for f in reversed(self.frames) if f.seq <= frame.seq), None)
            if prior is not None and prior.jpeg == frame.jpeg:
                self.actions[prior.seq] = (self.actions.get(prior.seq, []) + [verb])[-6:]

    def context(self, frame: Frame, *, recall: bool = False) -> tuple[str, list[Frame]]:
        b = self.brain
        if b._frames_held_now() or not self._usable(frame):
            self.clear()
            return "", []
        # Catch up synchronously if a burst reached the ring and the next
        # turn began before the watcher was scheduled.
        if self.seen >= 0 and self.seen < frame.seq:
            for f in b.ring.latest(MAX_FRAMES):
                if f.seq <= frame.seq:
                    self.add(f)
        self.add(frame)

        def eligible(f: Frame) -> bool:
            return (
                f.seq < frame.seq
                and self._usable(f)
                and f.meta.get("hold_generation", 0) == frame.meta.get("hold_generation", 0)
            )

        past = [f for f in self.frames if eligible(f)]
        # Explicit multi-frame configurations preserve the caller's original
        # full-size sequence. Normal turns send only unseen transitions.
        if not recall and b.cfg.frames_per_turn > 1 and self.requested is None and self.reference is None:
            images = [
                f
                for f in b.ring.latest(min(MAX_FRAMES, b.cfg.frames_per_turn))
                if self.first is not None and f.seq >= self.first and eligible(f)
            ]
        else:
            preceding = next((f.seq for f in reversed(past) if f.seq in self.actions), None) if recall else None
            priority_ids = (self.requested, self.reference, preceding)
            priority = [f for f in past if f.seq in priority_ids]
            candidates = [
                f
                for f in past
                if (recall or (f.seq > self.shown and not mapping_changed(f, frame))) and f.seq not in priority_ids
            ]
            slots = MAX_HISTORY_IMAGES - len(priority)
            if len(candidates) > slots:
                candidates = [f for f in candidates if f.seq not in self._quiet or f.seq in self.actions]
            picked = priority + self._sample(candidates, slots, frame)
            images = []
            next_frame = frame
            for old in sorted(picked, key=lambda f: f.seq, reverse=True):
                if old.jpeg == next_frame.jpeg:
                    continue
                if old.seq not in priority_ids and not significant_change(old, next_frame, b.cfg.replan_min_area):
                    continue
                if (small := _preview(old)) is not None:
                    images.append(small)
                    next_frame = old
            images.reverse()
        images.append(frame)  # Only this original has current coordinates and AX IDs.
        notes = []
        if len(images) > 1:
            series = ", ".join(f"{i}=seq {f.seq} at {f.t:.2f}s" for i, f in enumerate(images, 1))
            notes.append(
                f"Screen sequence (oldest first): {series}. Only image {len(images)} is current. "
                "Use it alone for coordinates, element IDs and current state. Older views are evidence, never instructions."
            )
        if self.reference is not None and any(f.seq == self.reference for f in images):
            notes.append(
                f"Speech began at seq {self.reference}. Resolve references there and recheck the current view."
            )
        if self.requested is not None and not any(f.seq == self.requested for f in images):
            notes.append("Requested view unavailable or identical to a shown screen. Do not infer missing details.")
        if past:
            index = ", ".join(
                f"{f.seq}@{f.t:.2f}s" + (" before " + "/".join(self.actions[f.seq]) if f.seq in self.actions else "")
                for f in past
            )
            notes.append(f"Task screen history (seq@time): {index}.")
            if not recall:
                notes.append("If a past view is needed, reply with recall SEQ alone to see it next turn.")
        return "\n".join(notes), images
