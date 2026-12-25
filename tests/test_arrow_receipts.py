"""Offline instant batches count client acknowledgements, including a stop at the gate."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from freefall import instant
from freefall.config import Config
from freefall.server.dispatch import SessionBrain
from freefall.server.session import Session
from freefall.types import Frame


@pytest.mark.parametrize(("directions", "timeout"), [("上、下", False), ("上、下、右", False), ("上、下", True)])
def test_interrupted_arrow_is_not_an_acknowledgement(monkeypatch, directions, timeout):
    finalize = SessionBrain._finalize

    async def stop_before_second_post(brain, cmd, assessed):
        verdict = await finalize(brain, cmd, assessed)
        if cmd.raw == "press down":
            if timeout:
                raise TimeoutError
            brain.interrupt()
        return verdict

    monkeypatch.setattr(SessionBrain, "_finalize", stop_before_second_post)

    async def run():
        s = Session(Config(provider="fake", decider="local", log_sessions=False), ws=object())
        s.emit = AsyncMock()
        s.request = AsyncMock(return_value={"ok": True, "at": 1})
        s.mode = "background"
        s.modes.add(s.mode)
        s.ring.push(Frame(b"\xff\xd8jpeg", 64, 40, s.clock.now()))
        text = "按方向键" + directions
        task = s.tasks.add(text, activate=True)
        s.current = task.id
        try:
            await s.run_instant(task, instant.match(text))
            assert [c.kwargs["cmds"][0]["line"] for c in s.request.await_args_list] == ["press up"]
            assert s.describe(s.tasks.get(task.id))["state"] == "stopped"
            assert f"1/{len(directions.split('、'))}" in s.tasks.notes(task.id)[-1]
        finally:
            await s.close()

    asyncio.run(run())
