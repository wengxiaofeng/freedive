"""Bounded recognition of complete local follow-up utterances."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine

from .early import EarlyTranscriber

# One active recognition and a few short follow-ups. Never silently drop a
# restriction under load: stop the running plan instead.
MAX_PENDING_FINALS = 4


class FallbackTranscripts:
    """One on-device reply per failed recording, bound to the original run."""

    def __init__(self) -> None:
        self._requested = False
        self._pending: tuple[tuple, str | None] | None = None

    def request(self, target: tuple, recording_id: str | None) -> None:
        self._requested = True
        self._pending = target, recording_id

    def discard(self) -> None:
        self._pending = None

    def claim(self, target: tuple, recording_id: str | None) -> bool:
        if self._pending is None:
            # A legacy client can send spoken text without using server STT.
            # Once fallback is in use, even an untagged late reply must not
            # turn into a new user command.
            return recording_id is None and not self._requested
        # A missing ID can only answer a recording made without one.
        if self._pending != (target, recording_id):
            return False
        self.discard()
        return True


class PendingFinals:
    """Keep listening for stop while another local transcript is outstanding."""

    def __init__(self) -> None:
        self.pending: set[asyncio.Task] = set()
        self.tail: asyncio.Task | None = None
        self.stopped = False
        self.error: BaseException | None = None

    def submit(
        self, recognition: Coroutine, release: Callable[[], None] | None, early: EarlyTranscriber | None
    ) -> None:
        task = self.tail = asyncio.create_task(recognition)
        self.pending.add(task)

        def finished(done: asyncio.Task) -> None:
            # This also runs for cancellation before the coroutine starts.
            self.pending.discard(done)
            if early:
                early.cancel()
            if release:
                release()
            if not done.cancelled() and (exc := done.exception()) and self.error is None:
                self.error = exc
                self.stop()

        task.add_done_callback(finished)

    def stop(self) -> None:
        self.stopped = True
        for task in self.pending:
            if task is not asyncio.current_task():
                task.cancel()

    async def drain(self) -> None:
        if self.pending:
            # The caller marks the whole batch stopped before cancelling it.
            # A backend can suppress cancellation and still return old text.
            await asyncio.shield(asyncio.gather(*self.pending, return_exceptions=True))
        if self.error is not None:
            raise self.error
