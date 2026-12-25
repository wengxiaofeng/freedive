"""Speech competes with real dispatcher turns. No microphone or server."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from freefall import audio, cli
from freefall.audio.voice import VoicePipeline
from freefall.config import Config
from freefall.decide.local import LocalDecider
from test_audio_cli import RATE, silence, tone
from test_brain import make
from test_chatgpt_provider import requests, run_memory
from test_codex_feedback import begin, echo, reply
from test_codex_session import audio as pcm, running, send
from test_early_stt import quiet, voiced


def test_first_pcm_holds_until_recognition_and_overlapping_stop_check_finish(monkeypatch):
    async def run():
        async with running(monkeypatch) as (s, steer, _):
            brain = s.planning
            first, second = asyncio.Event(), asyncio.Event()

            async def transcribe(data):
                if data == voiced(100):
                    await first.wait()
                    return "look at last week"
                await second.wait()
                return "(noise)"

            s.transcribe = transcribe
            pcm(s, voiced(100))
            assert brain.speech_paused
            await send(s, "input.audio.end")
            assert brain.speech_paused
            pcm(s, voiced(200))
            await send(s, "input.audio.end")
            first.set()
            await s.transcription
            steer.assert_called_once_with("look at last week")
            assert brain.speech_paused
            second.set()
            await asyncio.gather(*s._stop_checks)
            assert not brain.speech_paused

    asyncio.run(run())


@pytest.mark.parametrize("recording", [{"recording_id": "A"}, {}])
def test_apple_fallback_keeps_the_original_task_frozen(monkeypatch, recording):
    async def run():
        async with running(monkeypatch, stt="off") as (s, steer, _):
            brain = s.planning
            s.transcribe = AsyncMock(side_effect=RuntimeError("offline"))
            pcm(s, voiced(100))
            await send(s, "input.audio.end", **recording)
            await s.transcription
            assert brain.speech_paused
            await send(s, text="stale", spoken=True, expected_task_id="other", **recording)
            assert brain.speech_paused
            await send(s, text="the red one", spoken=True, expected_task_id=str(s.current), **recording)
            steer.assert_called_once_with("the red one")
            assert not brain.speech_paused

    asyncio.run(run())


@pytest.mark.parametrize("reply", [{"recording_id": "A"}, {}])
def test_typing_supersedes_an_earlier_apple_transcript_even_on_same_task(monkeypatch, reply):
    async def run():
        async with running(monkeypatch, stt="off") as (s, steer, _):
            key = str(s.current)
            s.transcribe = AsyncMock(side_effect=RuntimeError("offline"))
            pcm(s, voiced(100))
            await send(s, "input.audio.end", recording_id="A")
            await s.transcription
            assert s.planning.speech_paused and not s.pending_speech()
            await send(s, text="先不要点击，等我确认", expected_task_id=key)
            assert not s.planning.speech_paused
            await send(s, text="点击确定", spoken=True, expected_task_id=key, **reply)
            steer.assert_called_once_with("先不要点击，等我确认")

    asyncio.run(run())


def test_fallback_transcript_is_single_use_and_bound_to_the_newest_recording(monkeypatch):
    async def run():
        async with running(monkeypatch, stt="off") as (s, steer, _):
            key = str(s.current)
            s.transcribe = AsyncMock(side_effect=RuntimeError("offline"))
            for recording in ("A", "B"):
                pcm(s, voiced(100))
                await send(s, "input.audio.end", recording_id=recording)
                await s.transcription
            await send(s, text="stop", spoken=True, expected_task_id=key, recording_id="A")
            await send(s, text="old untagged reply", spoken=True, expected_task_id=key)
            assert s.planning.speech_paused and not s.job.done()
            for _ in range(2):
                await send(s, text="only explain", spoken=True, expected_task_id=key, recording_id="B")
            steer.assert_called_once_with("only explain")
            assert not s.planning.speech_paused

    asyncio.run(run())


@pytest.mark.parametrize("extra", [{"recording_id": "a"}, {"spoken": True, "recording_id": ""}])
def test_recording_id_is_only_valid_on_a_spoken_transcript(monkeypatch, extra):
    async def run():
        async with running(monkeypatch) as (s, steer, _):
            with pytest.raises(ValueError, match="recording id"):
                await send(s, text="click", **extra)
            steer.assert_not_called()

    asyncio.run(run())


def test_fallback_hold_expires_with_its_task(monkeypatch):
    async def run():
        async with running(monkeypatch, stt="off") as (s, _, finish):
            brain = s.planning
            s.transcribe = AsyncMock(side_effect=RuntimeError("offline"))
            pcm(s, voiced(100))
            await send(s, "input.audio.end", recording_id="A")
            await s.transcription
            assert brain.speech_paused
            finish.set()
            await s.job
            assert not brain.speech_paused
            assert s._fallback_release is None

    asyncio.run(run())


def test_stale_audio_and_silence_dont_leave_the_task_paused(monkeypatch):
    async def run():
        async with running(monkeypatch) as (s, steer, _):
            brain = s.planning
            s.transcribe = AsyncMock()
            pcm(s, voiced(100))
            assert brain.speech_paused
            await send(s, "input.audio.end", expected_task_id="old")
            assert not brain.speech_paused
            pcm(s, quiet(300))
            assert brain.speech_paused
            await send(s, "input.audio.end")
            await s.transcription
            assert not brain.speech_paused
            monkeypatch.setattr("freefall.server.session.MAX_TALK_S", 0)
            pcm(s, voiced(100))
            assert s.audio_overflow and brain.speech_paused
            await send(s, "input.audio.end")
            assert not brain.speech_paused
            s.transcribe.assert_not_called()
            steer.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize("phase", ["stream", "gate", "verification"])
def test_speech_discards_old_clicks_and_done_even_if_recognition_takes_longer(phase):
    b, _, backend, _ = make([], verify_done=phase == "verification")
    paused = asyncio.Event()
    assess = b.gate.assess
    release = None

    def speak():
        nonlocal release
        release = b.pause_for_speech()
        paused.set()

    async def gate(cmd, *args, **kwargs):
        if phase == "gate" and cmd.verb == "click":
            speak()
        return await assess(cmd, *args, **kwargs)

    async def verify(summary, _until):
        if summary == "old":
            speak()
        return 1.0

    b.gate.assess = gate
    b._verify_done = verify

    async def turn(t):
        if len(requests(t, "turn/start")) == 1:
            if phase == "stream":
                speak()
            actions = "" if phase == "verification" else "click 10 20\npress return\n"
            reply(t, actions + 'done "old"')
        else:
            reply(t, 'done "new"', "U2")

    async def consume(p):
        async with asyncio.timeout(3):
            b.provider = p
            run = asyncio.create_task(b.run("first"))
            await paused.wait()
            await asyncio.sleep(0.12)  # longer than a kill switch poll
            assert not run.done() and not backend.posted and b.speech_paused
            assert b.steer("revised")
            release()
            release()  # release must be idempotent
            return await run

    result, t = run_memory(turn, consume)
    assert result.summary == "new" and not backend.posted
    assert "revised" in requests(t, "turn/start")[-1]["input"][-1]["text"]


def test_output_free_turn_still_accepts_speech_steer():
    b, _, backend, _ = make([], verify_done=False)

    async def turn(t):
        pass

    async def update(t, msg):
        await echo(t, msg)
        reply(t, 'done "revised"')

    async def consume(p):
        async with asyncio.timeout(3):
            run = await begin(b, p)
            release = b.pause_for_speech()
            assert b.steer("new instructions")
            release()
            return await run

    result, t = run_memory(turn, consume, update)
    assert result.summary == "revised" and result.turns == 1
    assert not backend.posted and len(requests(t, "turn/steer")) == 1


@pytest.mark.parametrize("next_utterance", ["停止", RuntimeError("offline"), "换成上周的周报"])
def test_cli_vad_pauses_before_the_next_utterance_is_transcribed(monkeypatch, next_utterance):
    b, _, _, _ = make([])

    async def source():
        yield tone(0.6), RATE
        yield silence(1), RATE
        assert not b.speech_paused
        yield tone(0.6), RATE
        assert b.speech_paused
        yield silence(1), RATE

    stt = SimpleNamespace(name="fake", transcribe=AsyncMock(side_effect=["找出搜索框", next_utterance]))
    monkeypatch.setattr(audio, "mic_chunks", source)
    monkeypatch.setattr(audio, "make_stt", lambda *_: stt)

    async def run():
        cfg = Config(stt="fake", provider="chatgpt:", partial_every_s=0)
        await cli._voice_start(SimpleNamespace(voice_file=None), cfg, LocalDecider(), b, lambda _: None)
        await b._voice_task
        assert b.killswitch.stopped and not b.speech_paused

    asyncio.run(run())


def test_cancelled_voice_pipeline_drops_its_own_hold():
    async def run():
        b, _, _, _ = make([])
        paused = asyncio.Event()

        async def source():
            yield tone(0.6), RATE
            paused.set()
            await asyncio.Future()

        pipe = VoicePipeline(None, None, pause_for_speech=b.pause_for_speech)
        task = asyncio.create_task(pipe.run(source()))
        await paused.wait()
        assert b.speech_paused
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert not b.speech_paused

    asyncio.run(run())
