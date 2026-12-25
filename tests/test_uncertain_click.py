"""Only isolated command fixtures and a local test socket, never native input."""

import asyncio
from types import SimpleNamespace

import pytest
from brain_host import as_brain_host
from test_background_recovery import refuse
from test_brain import make
from test_server import ack, client, frame, send, until

from freefall.brain.completion import CompletionReview
from freefall.commands import Command, parse_line
from freefall.providers.fake import FakeProvider
from freefall.server.session import HEADER


def parse(line, *, x=10):
    control = dict(role="AXButton", id="btn", title="Open", x=x, y=10, w=60, h=20)
    cmd = parse_line(line, width=320, height=200, elements={1: control, 7: control})
    assert isinstance(cmd, Command)
    return cmd


@pytest.mark.parametrize(
    "old,new",
    [
        ("click 11 12", "click 12 12"),
        ("click 11 12", "double 11 12"),
        ("click 11 12", "press #7"),
        ("press #1", "click 66 21"),
        ("press #1", "press #7"),
        ("click 11 12", "drag 12 12 100 100"),
        ("click 11 12", "hold mouse"),
    ],
)
def test_uncertain_target_survives_an_intervening_key_and_a_new_ax_table(old, new):
    r = CompletionReview()
    r.unconfirmed_click(parse(old), turn=1)
    key = parse("press right")
    assert not r.blocks(key, sent=False)
    r.posted(key, turn=2)
    assert not r.blocks(parse("click 280 110"), sent=False)
    assert r.blocks(parse(new, x=180 if old == "press #1" else 10), sent=False, pointer=(12, 12))
    assert r.replayed and r.pending


@pytest.mark.parametrize("accepted", [True, False])
def test_only_a_user_correction_unlocks_the_moved_target(accepted):
    b, *_ = make([])
    b._review = CompletionReview()
    hit = parse("press #1").args["element"]
    b._review.unconfirmed_click(parse("click 12 12"), 1, lambda x, y: hit)
    b._updates = SimpleNamespace(correct=lambda text: accepted)
    assert b.steer("Click this button again") is accepted
    assert b._review.blocks(parse("press #7", x=180), sent=False) is not accepted


async def start(ws, s):
    await send(ws, "media.frame.meta", seq=17, display=7, captured=0.4)
    while "captured" not in s.ring.newest().meta:
        await asyncio.sleep(0.001)
    model = FakeProvider(script=["click 10 10\npress down\n", 'press right\nclick 11 10\ndone "unexpected"\n'])
    b = s.brain(planning=True, model=model)
    b.cfg.verify_done = False
    b.cfg.early_done_threshold = None
    work = asyncio.create_task(b.run("open and navigate"))
    command = (await until(ws, "computer.commands"))["cmds"][0]
    await refuse(ws, command, "ax_press_unconfirmed")  # posted at 1.0 on the client clock
    while not b._review.pending:
        await asyncio.sleep(0.001)
    return work, model


async def jpeg(ws, seq):
    await ws.send(HEADER.pack(1, 2.0, seq) + frame(seq, "black")[HEADER.size :])


@pytest.mark.parametrize("captured", [0.9, 1.0, None])
def test_recovery_requires_capture_after_the_click_and_discards_the_rewritten_click(monkeypatch, captured):
    as_brain_host(monkeypatch, "macos")

    async def run():
        async with asyncio.timeout(3), client("background", platform="macos", target_app="FixtureApp") as (ws, s):
            work, model = await start(ws, s)
            await jpeg(ws, 18)
            await asyncio.sleep(0.01)
            await send(ws, "media.frame.meta", seq=18, display=7, captured=captured)
            await asyncio.sleep(0.08)
            assert len(model.calls) == 1 and not work.done()
            await jpeg(ws, 19)
            await asyncio.sleep(0.08)  # the JPEG alone must not time out the metadata check
            assert len(model.calls) == 1 and not work.done()
            await send(ws, "media.frame.meta", seq=19, display=7, captured=1.5)
            command = (await until(ws, "computer.commands"))["cmds"][0]
            assert command["line"] == "press right" and command["frame_seq"] == 19
            await ack(ws, command)
            result = await work
            assert result.status == "unverified" and len(model.calls) == 2
            assert [item[2] for item in s.acted] == ["press right"]

    asyncio.run(run())


def test_display_switch_aborts_uncertain_recovery(monkeypatch):
    as_brain_host(monkeypatch, "macos")

    async def run():
        async with asyncio.timeout(3), client("background", platform="macos", target_app="FixtureApp") as (ws, s):
            work, model = await start(ws, s)
            await jpeg(ws, 18)
            await send(ws, "media.frame.meta", seq=18, display=8, captured=1.5)
            result = await work
            assert result.status == "stopped" and len(model.calls) == 1 and not s.acted

    asyncio.run(run())
