"""Real brain, parser, safety gate and Codex transport with a scripted RPC peer."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image
from test_brain import make
from test_chatgpt_provider import note, requests, run_memory, tool_request, waiting_turn

from freefall import audio, cli
from freefall.audio import local_speech
from freefall.brain import updates
from freefall.capture.gate import ChangeGate, encode_jpeg
from freefall.capture.keyframes import significant_change
from freefall.config import Config, load_config
from freefall.decide.local import LocalDecider
from freefall.elements import ElementStore
from freefall.safety.egress import screen_stays_local
from freefall.safety.killswitch import KillSwitch
from freefall.types import Frame


def screen(color="white", size=(320, 200), **meta):
    img = Image.new("RGB", size, color)
    return Frame(encode_jpeg(img), *size, t=0, meta=meta)


def push(b, f):
    f.t = b.clock.now()
    return b.ring.push(f)


def test_color_change_can_pass_capture_before_the_next_heartbeat():
    red, green = (Image.new("RGB", (320, 200), color) for color in ("red", "green"))
    for color in (False, True):
        gate = ChangeGate(color=color)
        assert gate.check(red, 0)[0]
        assert gate.check(green, 0.1)[:2] == (color, color)
        assert not gate.check(green, 0.2)[0]


def test_selection_ignores_carets_and_finds_a_small_dense_popup():
    before = screen()
    assert not significant_change(before, screen(), 0.02)
    assert not significant_change(before, screen("#fafafa"), 0.02)
    assert significant_change(screen("red"), screen("green"), 0.02)  # almost identical luma
    img = Image.new("RGB", (320, 200), "white")
    for pos in [(10, 10, 12, 25), (280, 150, 282, 165)]:
        img.paste("black", pos)
    assert not significant_change(before, Frame(encode_jpeg(img), 320, 200, 1), 0.02)
    img.paste("black", (80, 80, 118, 118))
    assert significant_change(before, Frame(encode_jpeg(img), 320, 200, 2), 0.02)
    assert significant_change(before, screen(windows=2), 0.02)
    assert not significant_change(before, Frame(b"broken", 320, 200, 3), 0.02)


@pytest.mark.parametrize("name", ["chatgpt:", "codex:default"])
@pytest.mark.parametrize("model", ["whisper:small", None])
def test_codex_defaults_do_not_spend_an_unrelated_api_key(monkeypatch, tmp_path, name, model):
    config = tmp_path / "empty.toml"
    config.write_text("")
    for key in ("FREEFALL_STT", "FREEFALL_DECIDER", "FREEFALL_FPS", "FREEFALL_PROVIDER"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(local_speech, "downloaded", lambda: model)
    cfg = load_config(config, app_provider=name)
    assert cfg.stt == (model or "off") and cfg.decider == "local" and cfg.fps == 15
    assert not screen_stays_local(cfg)  # Codex still sees the screen
    cli.serve_notes(cfg)
    assert cfg.stt == (model or "off") and cfg.decider == "local"
    explicit = load_config(config, dict(provider=name, stt="whisper-local", decider="openai:explicit", fps=6))
    assert (explicit.stt, explicit.decider, explicit.fps) == ("whisper-local", "openai:explicit", 6)


async def begin(b, provider):
    b.provider = provider
    run = asyncio.create_task(b.run("find yesterday's report"))
    while not getattr(b.provider, "can_steer", False):
        if run.done():
            pytest.fail(str(run.result()))
        await asyncio.sleep(0)
    return run


async def echo(t, msg):
    t.from_codex.put_nowait({"id": msg["id"], "result": {"turnId": "U"}})
    t.from_codex.put_nowait(
        note("item/started", item={"type": "userMessage", "clientId": msg["params"]["clientUserMessageId"]})
    )


def reply(t, line, turn="U"):
    thread = requests(t, "turn/start")[-1]["threadId"]
    t.from_codex.put_nowait(tool_request(line, threadId=thread, turnId=turn))
    t.from_codex.put_nowait(note("turn/completed", threadId=thread, turn={"id": turn, "status": "completed"}))


def test_correction_during_cold_start_sends_only_the_revised_goal():
    b, _, backend, _ = make([], verify_done=False)

    async def turn(t):
        reply(t, 'done "revised"')

    async def consume(base):
        async with asyncio.timeout(3):
            release = asyncio.Event()
            connect = base._client

            async def slow_connection():
                await release.wait()
                return await connect()

            base._client = slow_connection
            warm = base.prepare_task("initial prompt")
            b.provider = base
            run = asyncio.create_task(b.run("find yesterday's report"))
            while not b.provider._busy and not run.done():
                await asyncio.sleep(0)
            assert b.steer("last week instead")
            while b._turn_no < 2 and not run.done():
                await asyncio.sleep(0)
            assert not warm.cancelled()
            release.set()
            return await run

    result, t = run_memory(turn, consume)
    assert result.status == "done" and not backend.posted
    (only,) = requests(t, "turn/start")
    assert "last week instead" in only["input"][-1]["text"]


def test_user_correction_persists_through_the_next_turn_of_the_same_thread():
    b, _, _, _ = make([], verify_done=False)
    assert not b.steer("too early")

    async def turn(t):
        if len(requests(t, "turn/start")) == 2:
            reply(t, 'done "revised"', "U2")

    async def update(t, msg):
        await echo(t, msg)
        reply(t, "wait 1")

    async def consume(p):
        async with asyncio.timeout(3):
            run = await begin(b, p)
            assert b.steer("换成上周的周报")
            result = await run
            assert not b.steer("too late")
            assert b.provider is p
            return result

    result, t = run_memory(turn, consume, update)
    assert result.status == "done" and result.turns == 2
    assert len(requests(t, "thread/start")) == 1 and len(requests(t, "thread/unsubscribe")) == 1
    assert "换成上周" in requests(t, "turn/steer")[0]["input"][0]["text"]
    assert "换成上周" in requests(t, "turn/start")[1]["input"][-1]["text"]


def test_done_still_checks_the_result_without_waiting_for_a_codex_postscript():
    b, _, backend, _ = make([], verify_done=True)
    b._verify_done = AsyncMock(return_value=0.95)

    async def turn(t):
        # No turn/completed: the server is still writing its chat response.
        t.from_codex.put_nowait(tool_request('done "green"\nclick 10 20'))

    async def consume(p):
        b.provider = p
        return await asyncio.wait_for(b.run("what color?"), 2)

    result, t = run_memory(turn, consume)
    assert result.status == "done" and result.summary == "green" and not backend.posted
    b._verify_done.assert_awaited_once_with("green", None)
    assert requests(t, "turn/interrupt") == [{"threadId": "T", "turnId": "U"}]


@pytest.mark.parametrize("race", ["tool", "unsupported", "second_correction"])
def test_unconfirmed_correction_discards_old_commands_and_replans(race):
    b, _, backend, _ = make([], verify_done=False)

    async def turn(t):
        if len(requests(t, "turn/start")) == 2:
            reply(t, 'done "new"', "U2")

    async def update(t, msg):
        if race == "unsupported":
            t.from_codex.put_nowait({"id": msg["id"], "error": {"message": "unsupported"}})
        elif race == "second_correction":
            assert b.steer("include the date")
        else:
            t.from_codex.put_nowait({"id": msg["id"], "result": {"turnId": "U"}})
        reply(t, "click 10 20")

    async def consume(p):
        async with asyncio.timeout(3):
            run = await begin(b, p)
            assert b.steer("last week instead")
            return await run

    result, t = run_memory(turn, consume, update)
    assert result.summary == "new" and not backend.posted
    assert requests(t, "turn/interrupt") == [{"threadId": "T", "turnId": "U"}]
    prompt = requests(t, "turn/start")[-1]["input"][-1]["text"]
    assert "last week instead" in prompt
    if race == "second_correction":
        assert "include the date" in prompt


@pytest.mark.parametrize("when", ["assessment", "verification"])
def test_correction_cancels_queued_commands_and_outdated_verification(when):
    b, _, backend, _ = make([], verify_done=when == "verification")
    assess = b.gate.assess

    async def interrupt(cmd, *args, **kwargs):
        if cmd.verb == "click":
            assert b.steer("use last week instead")
        return await assess(cmd, *args, **kwargs)

    async def verify(summary, _until):
        if summary == "old":
            assert b.steer("use last week instead")
        return 1.0

    b.gate.assess = interrupt
    b._verify_done = verify

    async def turn(t):
        if len(requests(t, "turn/start")) == 1:
            actions = "click 10 20\npress return\n" if when == "assessment" else ""
            reply(t, actions + 'done "old"')
        else:
            reply(t, 'done "new"', "U2")

    async def consume(p):
        b.provider = p
        return await asyncio.wait_for(b.run("yesterday"), 3)

    result, t = run_memory(turn, consume)
    assert result.summary == "new" and result.turns == 2 and not backend.posted
    assert "last week" in requests(t, "turn/start")[-1]["input"][-1]["text"]


def test_after_two_updates_next_change_starts_a_fresh_turn(monkeypatch):
    monkeypatch.setattr(updates, "SETTLE_S", 0.01)
    monkeypatch.setattr(updates, "MIN_INTERVAL_S", 0.01)
    b, _, _, _ = make([], verify_done=False)
    push(b, screen())
    final = screen("blue")

    async def turn(t):
        if len(requests(t, "turn/start")) == 2:
            reply(t, 'done "latest"', "U2")

    async def update(t, msg):
        await echo(t, msg)
        push(b, screen("green") if len(requests(t, "turn/steer")) == 1 else final)

    async def consume(p):
        async with asyncio.timeout(3):
            run = await begin(b, p)
            push(b, screen("black"))
            return await run

    result, t = run_memory(turn, consume, update)
    assert result.summary == "latest" and result.turns == 2
    first, second = requests(t, "turn/steer")
    assert "keeps changing" not in first["input"][-1]["text"]
    assert "keeps changing" in second["input"][-1]["text"]
    assert requests(t, "turn/start")[-1]["input"][0]["url"] == final.data_url()


def test_keyframe_replaces_the_parser_and_dispatch_frame(monkeypatch):
    monkeypatch.setattr(updates, "SETTLE_S", 0.03)
    b, _, _, d = make([], verify_done=False)
    push(b, screen())
    fresh = screen("black", (640, 300))
    dispatched = []
    dispatch = b._dispatch

    async def record(cmd, timing, frame, *args):
        dispatched.append(frame.seq)
        await dispatch(cmd, timing, frame, *args)

    b._dispatch = record

    async def update(t, msg):
        await echo(t, msg)
        reply(t, 'click 510 220\ndone "ok"')  # outside the original frame

    async def consume(p):
        async with asyncio.timeout(3):
            run = await begin(b, p)
            for _ in range(5):
                push(b, screen("white"))
            push(b, screen("blue"))
            push(b, fresh)
            return await run

    result, t = run_memory(waiting_turn, consume, update)
    assert result.status == "done" and result.turns == 1
    assert dispatched == [fresh.seq, fresh.seq]
    assert all(t.frame_t == fresh.t for t in result.timings)
    assert all("needs_replan" not in c["questions"] for c in d.calls)
    (params,) = requests(t, "turn/steer")
    assert params["input"][0]["url"] == fresh.data_url()
    assert "640x300" in params["input"][-1]["text"]


def test_accessibility_change_replaces_old_ids_even_with_identical_pixels():
    b, _, _, _ = make([], verify_done=False)
    b.elements = ElementStore()

    def controls(n):
        f = push(b, screen())
        row = dict(n=n, role="AXButton", title=f"Button {n}", x=30, y=10, w=80, h=40)
        b.elements.receive(dict(table=f"t{n}", frame_seq=f.seq, frame=[320, 200], elements=[row]))

    controls(1)

    async def update(t, msg):
        await echo(t, msg)
        reply(t, 'box #2 "new"\ndone "shown"')

    async def consume(p):
        async with asyncio.timeout(3):
            run = await begin(b, p)
            controls(2)
            return await run

    result, t = run_memory(waiting_turn, consume, update)
    assert result.commands == 2 and b.table.table == "t2"
    prompt = requests(t, "turn/steer")[0]["input"][-1]["text"]
    assert "Button 2" in prompt and "Button 1" not in prompt


def test_capture_hold_never_sends_a_pre_resume_frame(monkeypatch):
    monkeypatch.setattr(updates, "SETTLE_S", 0.01)
    b, _, _, _ = make([], verify_done=False)
    push(b, screen())
    held = False
    b.frames_held = lambda: ("secure field", 0.0) if held else None
    b.frame_ready = lambda f: not f.meta.get("stale")
    safe = screen("green")

    async def update(t, msg):
        await echo(t, msg)
        reply(t, 'done "ok"')

    async def consume(p):
        nonlocal held
        async with asyncio.timeout(3):
            run = await begin(b, p)
            held = True
            push(b, screen("black"))
            await asyncio.sleep(0.06)
            held = False
            push(b, screen("red", stale=True))
            await asyncio.sleep(0.06)
            push(b, safe)
            return await run

    result, t = run_memory(waiting_turn, consume, update)
    assert result.status == "done"
    (params,) = requests(t, "turn/steer")
    assert params["input"][0]["url"] == safe.data_url()


def test_cli_voice_finals_correct_the_task_and_stop_locally(monkeypatch):
    from test_audio_cli import RATE, silence, tone

    async def source():
        for _ in range(3):
            yield tone(0.6), RATE
            yield silence(1), RATE

    stt = SimpleNamespace(
        name="fake", transcribe=AsyncMock(side_effect=["打开周报", "等一下，换成上周的周报", "停止。"])
    )
    monkeypatch.setattr(audio, "mic_chunks", source)
    monkeypatch.setattr(audio, "make_stt", lambda *_: stt)
    brain = SimpleNamespace(add_utterance=Mock(), steer=Mock(), killswitch=KillSwitch())

    async def consume():
        cfg = Config(stt="fake", provider="chatgpt:", partial_every_s=60)
        first = await cli._voice_start(SimpleNamespace(voice_file=None), cfg, LocalDecider(), brain, lambda _: None)
        await brain._voice_task
        assert first == "打开周报"
        brain.steer.assert_called_once_with("等一下，换成上周的周报")
        assert brain.killswitch.stopped

    asyncio.run(consume())
