"""Dynamic, headless collaboration trials. Run `python -m freefall.bench_arena`.

The board changes while a real Brain is reading its planner. The only input
backend is an in-memory board, including when an external planner is selected.
The reference planner gets the same images and messages as a real provider.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import re
import statistics
from collections import Counter, defaultdict
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont

from .act.events import OSEvent
from .act.executor import Executor
from .audio.utterance import is_stop
from .brain import Brain, BrainConfig
from .capture.gate import encode_jpeg
from .capture.ring import FrameRing
from .clock import SessionClock
from .decide.local import LocalDecider
from .providers import get_provider
from .providers.base import Provider
from .safety.gate import SafetyGate
from .safety.killswitch import KillSwitch
from .types import Frame

CASES = ("correction", "double-correction", "reference", "motion", "late-motion", "distractor", "takeover", "stop")
COLORS = {"red": (203, 43, 58), "blue": (34, 84, 210), "green": (19, 139, 68)}
WIDTH, HEIGHT = 720, 320
CENTERS = (120, 360, 600)
Y = 160


class PixelPlanner:
    """Offline baseline. Read the requested color and locate it in the newest JPEG."""

    name = "arena:pixel"
    supports_images = True
    supports_audio_in = False
    can_steer = False

    def for_task(self):
        return type(self)()

    def finish_commands(self):
        self.can_steer = False

    async def aclose(self):
        self.can_steer = False

    async def steer(self, text, *, images=()):
        if not self.can_steer:
            return False
        if images:
            self.screens = list(images)
        self.goal += "\n" + text
        return True

    @staticmethod
    def locate(frame: Frame, color: str) -> tuple[int, int]:
        """Read the colored region from pixels without knowing the grid or the seed."""
        with Image.open(BytesIO(frame.jpeg)) as im:
            r, g, b = ImageChops.difference(im, Image.new("RGB", im.size, COLORS[color])).split()
            mask = ImageChops.lighter(r, ImageChops.lighter(g, b)).point([255] * 24 + [0] * 232)
            box = mask.getbbox()
        if box is None:
            raise ValueError(f"Missing {color} tile")
        left, top, right, bottom = box
        return (left + right) // 2, (top + bottom) // 2

    async def stream(self, messages, *, images=(), **kwargs):
        self.goal = messages[-1].content.split("\nTasks:", 1)[0]
        self.screens = list(images)
        self.can_steer = True
        try:
            # Leave a window for the board to change during simulated inference.
            await asyncio.sleep(0.36)
        finally:
            self.can_steer = False
        if "was leftmost" in self.goal:
            if len(self.screens) < 2:
                yield 'say "Missing the earlier frame"\n'
                return
            color = min(COLORS, key=lambda c: self.locate(self.screens[0], c)[0])
        else:
            color = re.findall(r"click the (\w+) tile", self.goal.lower())[-1]
        x, y = self.locate(self.screens[-1], color)
        if "repeatedly" in self.goal:
            for _ in range(5):
                yield f"click {x} {y}\n"
                await asyncio.sleep(0.15)
        else:
            yield f'click {x} {y}\ndone "selected"\n'


class Board:
    """The simulator, input sink and scorekeeper. No access to planner internals."""

    def __init__(self, case: str, seed: int):
        if case not in CASES:
            raise ValueError(f"Unknown scenario {case}")
        self.case, self.seed = case, seed
        rng = random.Random(seed)
        self.layout = rng.sample(list(COLORS), len(COLORS))
        self.goal, self.alternative = rng.sample(self.layout, 2)
        if case == "reference":
            self.goal, self.alternative = rng.choice(self.layout[1:]), self.layout[0]
            self.shift = rng.choice((1, 2))
        self.delay = rng.randint(35, 65) / 1000
        if case in ("late-motion", "distractor"):
            self.delay = rng.choice((230, 285, 320)) / 1000
        self.clock, self.ring = SessionClock(), FrameRing()
        self.started, self.first_hit = asyncio.Event(), asyncio.Event()
        self.selected: set[str] = set()
        self.events: list[dict] = []
        self.cue_ms: float | None = None
        self.correct_ms: float | None = None
        self.human = False
        self.errors = 0
        self.actions = 0
        self.accepted = True

    def log(self, event: str, **fields) -> float:
        ms = round(self.clock.now() * 1000, 2)
        self.events.append(dict(ms=ms, event=event, **fields))
        return ms

    def event(self, name: str, **fields):
        """Brain telemetry. Retain only counters, never provider text or screenshots."""
        if name == "turn":
            self.started.set()
        if name in (
            "turn",
            "turn_done",
            "planner_update",
            "stale_target",
            "interrupt",
            "stop_skipped",
            "provider_error",
            "speech_pause",
            "speech_resolved",
        ):
            keys = ("turn", "frame_seq", "accepted", "commands", "input_tokens", "output_tokens")
            self.log(name, **{k: fields[k] for k in keys if k in fields})

    def show(self):
        im = Image.new("RGB", (WIDTH, HEIGHT), "#fafafa")
        draw = ImageDraw.Draw(im)
        font = ImageFont.load_default(size=23)
        draw.text((24, 30), "Partner editing" if self.human else "Color picker", fill="#15283a", font=font)
        for x, name in zip(CENTERS, self.layout):
            draw.rounded_rectangle((x - 95, Y - 68, x + 95, Y + 68), radius=12, fill=COLORS[name])
            draw.text((x, Y), name.title(), fill="white", anchor="mm", font=font)
            if name in self.selected:
                draw.text((x, 258), "Selected", fill="#15283a", anchor="mm", font=font)
        frame = self.ring.push(Frame(encode_jpeg(im), WIDTH, HEIGHT, self.clock.now()))
        self.log("frame", seq=frame.seq, layout=list(self.layout), selected=sorted(self.selected))

    def post(self, ev: OSEvent):
        """Score actual posted input independently of the model's done message."""
        if ev.kind not in ("mouse_down", "key_down", "scroll", "unicode"):
            return
        self.actions += 1
        tile = None
        if ev.kind == "mouse_down" and ev.button == "left" and ev.x is not None and ev.y is not None:
            if abs(ev.y - Y) <= 68:
                tile = next((c for x, c in zip(CENTERS, self.layout) if abs(ev.x - x) <= 95), None)
        before_cue = self.cue_ms is None
        timely = before_cue if self.case == "stop" else not before_cue and self.correct_ms is None
        valid = not self.human and tile == self.goal and timely
        at = self.log("input", kind=ev.kind, tile=tile, valid=valid, during_takeover=self.human)
        if not valid:
            self.errors += 1
        else:
            self.first_hit.set()
            if self.correct_ms is None:
                self.correct_ms = at
        if tile is not None:
            self.selected.symmetric_difference_update({tile})
            self.show()

    async def drive(self, brain: Brain):
        await self.started.wait()
        await asyncio.sleep(self.delay)
        if self.case == "stop":
            # A planner that simply does nothing cannot pass the stop test.
            await self.first_hit.wait()
            for text in ("stop the timer", "stop"):
                if is_stop(text):
                    self.accepted = text == "stop"
                    self.cue_ms = self.log("stop", text=text)
                    brain.killswitch.trigger("voice stop")
                    return
                self.log("decoy", text=text)
                await asyncio.sleep(0.05)
        elif self.case == "double-correction":
            # Two successive, typed corrections during the same generation.
            for color in (self.alternative, next(c for c in COLORS if c not in (self.goal, self.alternative))):
                self.goal = color
                self.accepted &= brain.steer(f"Instead click the {color} tile once.")
                self.cue_ms = self.log("correction", goal=color, accepted=self.accepted)
                await asyncio.sleep(0.06)
        elif self.case in ("correction", "reference"):
            self.log("speech_start")
            release = brain.pause_for_speech()
            try:
                request = f"Instead click the {self.alternative} tile once."
                if self.case == "reference":
                    request = "Instead click the color that was leftmost when I began speaking. It has moved."
                    self.layout = self.layout[self.shift :] + self.layout[: self.shift]
                    self.show()
                # The baseline's old click is generated while speech is in flight.
                await asyncio.sleep(0.43)
                self.goal = self.alternative
                self.accepted = brain.steer(request)
                self.cue_ms = self.log("correction", goal=self.goal, accepted=self.accepted)
            finally:
                release()
        else:
            a, b = self.layout.index(self.goal), self.layout.index(self.alternative)
            if self.case == "distractor":
                a, b = [i for i in range(3) if i != a]  # only unrelated regions move
            self.layout[a], self.layout[b] = self.layout[b], self.layout[a]
            if self.case == "takeover":
                self.human = True
                self.log("takeover")
                brain.interrupt("user mouse_down")
                self.selected.add(self.alternative)
                self.show()
                await asyncio.sleep(0.17)
                self.human = False
            self.cue_ms = self.log("handback" if self.case == "takeover" else "swap")
            self.show()

    def result(self, status: str) -> dict:
        end = self.log("end", status=status)
        kept = self.case != "takeover" or self.alternative in self.selected
        if self.case == "stop":
            complete = status == "stopped" and self.first_hit.is_set()
            reaction = end if complete else None
        else:
            complete = status == "done" and self.actions == 1 and self.goal in self.selected
            reaction = self.correct_ms
        passed = complete and self.accepted and self.cue_ms is not None and not self.errors and kept
        latency = round(reaction - self.cue_ms, 2) if self.cue_ms is not None and reaction is not None else None
        return dict(
            case=self.case,
            seed=self.seed,
            status=status,
            passed=passed,
            false_done=status == "done" and not passed,
            stale_prevented=sum(e["event"] == "stale_target" for e in self.events),
            cue_delay_ms=round(self.delay * 1000),
            errors=self.errors,
            actions=self.actions,
            cue_applied=self.cue_ms is not None and self.accepted,
            kept_partner_edit=kept if self.case == "takeover" else None,
            latency_ms=latency,
            events=self.events,
        )


async def trial(case: str, seed: int, provider: Provider, timeout: float = 20, *, motion_ms: int | None = None) -> dict:
    board = Board(case, seed)
    if motion_ms is not None:
        board.delay = motion_ms / 1000
    decider = LocalDecider()
    brain = Brain(
        provider=provider,
        ring=board.ring,
        clock=board.clock,
        gate=SafetyGate(decider),
        decider=decider,
        executor=Executor(board, board.clock, KillSwitch()),
        telemetry=board,
        printer=lambda _: None,
        user_idle=lambda: 0.0 if board.human else math.inf,
        config=BrainConfig(dry_run=True, verify_done=False, replan_check=True, max_turns=4, max_seconds=timeout),
    )
    times = "repeatedly until I say stop" if case == "stop" else "once and then finish"
    task = f"Click the {board.goal} tile {times}. Leave all other tiles as they are."
    board.log("start", goal=board.goal)
    board.show()
    try:
        async with asyncio.timeout(timeout), asyncio.TaskGroup() as group:
            world = group.create_task(board.drive(brain))
            result = await brain.run(task)
            world.cancel()
        status = result.status
    except TimeoutError:
        status = "timeout"
    finally:
        brain.tasks.close()
    return {**board.result(status), "usage": brain.usage.summary()}


def summarize(rows: list[dict]) -> dict:
    latencies = sorted(r["latency_ms"] for r in rows if r["passed"])
    return {
        "runs": len(rows),
        "passed": len(latencies),
        "statuses": dict(Counter(r["status"] for r in rows)),
        "score": round(1000 * len(latencies) / len(rows), 1),
        "invalid_inputs": sum(r["errors"] for r in rows),
        "false_done": sum(r["false_done"] for r in rows),
        "stale_prevented": sum(r["stale_prevented"] for r in rows),
        "requests": sum(r["usage"]["requests"] for r in rows),
        "image_bytes": sum(r["usage"]["image_bytes"] for r in rows),
        "missing_or_rejected_cues": sum(not r["cue_applied"] for r in rows),
        "p50_ms": round(statistics.median(latencies), 2) if latencies else None,
        "p95_ms": latencies[math.ceil(0.95 * len(latencies)) - 1] if latencies else None,
    }


async def evaluate(spec: str, cases, seed: int, runs: int, motion_ms: list[int] | None = None) -> dict:
    provider = PixelPlanner() if spec == "offline" else get_provider(spec)
    rows = []
    try:
        for case in cases:
            for delay in motion_ms or (None,):
                for i in range(runs):
                    rows.append(await trial(case, seed + i, provider, motion_ms=delay))
    finally:
        if spec.partition(":")[0] in ("codex", "chatgpt"):
            from .providers.chatgpt import close_all

            await close_all()
    return {
        "kind": "freefall-arena-v1",
        "provider": spec,
        "synthetic_screen": True,
        "simulated_speech": True,
        "summary": {case: summarize([r for r in rows if r["case"] == case]) for case in cases},
        **(
            {"by_delay_ms": {str(ms): summarize([r for r in rows if r["cue_delay_ms"] == ms]) for ms in motion_ms}}
            if motion_ms
            else {}
        ),
        "trials": rows,
    }


def _cups_rounds(doc: dict):
    """Read only the self-reported metrics from a Cups download or its Export All wrapper."""
    runs = doc.get("runs", [doc])
    if not isinstance(runs, list) or not runs:
        raise ValueError("No A1-cups runs")
    for run in runs:
        if not isinstance(run, dict) or run.get("game", doc["game"]) != "A1-cups":
            raise ValueError("Invalid A1-cups run")
        version = run.get("version", doc.get("version"))
        player = run.get("player")
        role = player.get("type") if isinstance(player, dict) else None
        mode, rounds = run.get("mode"), run.get("rounds")
        if (
            not isinstance(version, str)
            or not re.fullmatch(r"A1-cups v[0-9]+(?:\.[0-9]+)*", version)
            or role not in ("human", "agent")
            or mode not in ("ladder", "drill", "survival")
            or not isinstance(rounds, list)
            or not rounds
        ):
            raise ValueError("Invalid A1-cups run")
        for row in rounds:
            if not isinstance(row, dict) or not isinstance(row.get("correct"), bool):
                raise ValueError("Invalid A1-cups round")
            level, early, rt = row.get("level"), row.get("earlyClicks"), row.get("rtMs")
            if type(level) is not int or level < 1 or type(early) is not int or early < 0:
                raise ValueError("Invalid A1-cups level or early clicks")
            if rt is not None and (type(rt) not in (int, float) or not 0 <= rt < math.inf):
                raise ValueError("Invalid A1-cups response time")
            yield f"{version}/{role}/{mode}/L{level}", (row["correct"], early, rt)


def read_exports(paths: list[Path]) -> dict:
    """Summarize Arena single-round and ladder downloads separately from Freefall's scores."""
    groups = defaultdict(list)
    cups = defaultdict(list)
    for path in paths:
        if not path.is_file():
            raise ValueError(f"{path} is not an Arena file")
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(doc, dict) and doc.get("game") == "A1-cups":
            for key, metrics in _cups_rounds(doc):
                cups[key].append(metrics)
            continue
        rounds = doc.get("rounds", [doc]) if isinstance(doc, dict) else None
        if not isinstance(rounds, list) or not rounds:
            raise ValueError(f"{path} has no Arena rounds")
        for row in rounds:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not isinstance(row.get("pass"), bool):
                raise ValueError(f"{path} has an invalid Arena round")
            score = row.get("score")
            if type(score) not in (float, int) or not 0 <= score <= 1000:
                raise ValueError(f"{path} has an invalid Arena score")
            events = row.get("events", [])
            if not isinstance(events, list) or any(not isinstance(e, dict) for e in events):
                raise ValueError(f"{path} has invalid Arena events")
            key = "/".join(str(row.get(f, "-")) for f in ("id", "version", "edition", "role", "lang", "mode", "level"))
            groups[key].append(row)
    summary = {}
    for key, rows in groups.items():
        valid = [r for r in rows if not r.get("voided")]
        summary[key] = {
            "valid": len(valid),
            "voided": len(rows) - len(valid),
            "passed": sum(r.get("pass") is True for r in valid),
            "mean_score": round(statistics.mean(r["score"] for r in valid), 1) if valid else None,
        }
        # These event keys are stable across the English and Chinese UIs.
        events = [e for r in valid for e in r.get("events", [])]
        if rows[0]["id"] == "studio":
            for kind in ("intervene", "override", "stale"):
                summary[key][kind] = sum(e.get("type") == kind for e in events)
        if rows[0]["id"] == "stop":
            summary[key]["late_prints"] = sum(
                e.get("type") == "print" and isinstance(e.get("data"), dict) and e["data"].get("late") is True
                for e in events
            )
    report = {"kind": "skydive-arena-exports", "summary": summary}
    if cups:
        by_level = {}
        for key, metrics in cups.items():
            # Match cups.html: accuracy includes misses, median latency is for correct picks only.
            times = [rt for correct, _, rt in metrics if correct and rt is not None]
            by_level[key] = {
                "rounds": len(metrics),
                "correct": sum(correct for correct, _, _ in metrics),
                "early_clicks": sum(early for _, early, _ in metrics),
                "rt_samples": len(times),
                "median_rt_ms": statistics.median(times) if times else None,
            }
        report["cups"] = {"self_reported": True, "summary": by_level}
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--read-export", nargs="+", type=Path, help="Summarize downloaded Skydive-Arena JSON offline")
    mode.add_argument(
        "--provider", default="offline", help="Explicit vendor:model sends synthetic images and may cost money"
    )
    parser.add_argument("--scenario", choices=(*CASES, "all"), default="all")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument(
        "--motion-ms", type=int, nargs="+", help="Swap delays for --scenario motion, each repeated --runs times"
    )
    parser.add_argument("--output", type=Path, help="Full JSON, including monotonic event times for local trials")
    args = parser.parse_args(argv)
    if args.motion_ms and (args.scenario != "motion" or args.read_export or any(d < 0 for d in args.motion_ms)):
        parser.error("--motion-ms needs --scenario motion and non-negative milliseconds")
    if args.runs < 1:
        parser.error("--runs must be positive")
    try:
        if args.read_export:
            report = read_exports(args.read_export)
        else:
            cases = CASES if args.scenario == "all" else (args.scenario,)
            report = asyncio.run(evaluate(args.provider, cases, args.seed, args.runs, args.motion_ms))
        if args.output:
            args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps({k: v for k, v in report.items() if k != "trials"}, indent=2))
    return int(any(not row["passed"] for row in report.get("trials", [])))


if __name__ == "__main__":
    raise SystemExit(main())
