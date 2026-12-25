"""Per-run bridge from the streaming planner to an acknowledging client."""

import asyncio
import base64
import json
import math
import os
import uuid
from contextlib import contextmanager, suppress
from io import BytesIO

from PIL import Image
from .. import draw
from ..act.quartz import DryRunBackend
from ..act.events import sync_held
from ..act.executor import Executor, ExecResult
from ..brain.loop import AX_UNCERTAIN, NO_ACKNOWLEDGEMENT, STOPPED_BEFORE_SEND, Brain
from ..capture.keyframes import mapping_changed
from ..capture.ring import shows_after
from ..capture.targets import CONTACT, stale, wait_for_mapping
from ..clock import ActionTiming
from ..commands import (
    COORD_VERBS,
    ELEMENT_REF_VERBS,
    GUIDE_VERBS,
    MAX_ACT_LINES,
    MUTATING,
    Command,
    describe_command,
    parse_line,
)
from ..elements import _clean_text
from ..platforms import resolve_platform
from ..visual_trigger import parse_trigger
from ..act.keys import normalize_key
from ..safety.gate import MODIFIER_KEYS, SafetyGate, _unside
from ..tasks.routines import Recording
from . import shortcuts
from .browser import BrowserRun
from .local_tabs import TabAction


def target(cmd, frame):
    if cmd.verb in ELEMENT_REF_VERBS:
        el = cmd.args["element"]
        return dict(x=el["x"] + el["w"] // 2, y=el["y"] + el["h"] // 2, display=frame.meta.get("display", 0))
    if cmd.verb not in COORD_VERBS:
        return None
    a = cmd.args
    return dict(
        x=a.get("x", a.get("x1")),
        y=a.get("y", a.get("y1")),
        display=frame.meta.get("display", 0),
    )


CLIPBOARD_NOTICE = "I copied a picture to your clipboard. It replaced what you had copied before."

# Windows Drive types one character per SendInput call with a 15 ms pause
# (keys.rs TYPE_GAP_MS, public #939, #1129): 1,000 characters take about 15 s,
# inside the 30 s the brain waits for a command. A longer line is refused here
# before it gets a command id, and the model is told to split it.
WINDOWS_DRIVE_TYPE_CHARS = 1_000


def type_too_long(cmd: Command, mode: str, platform: str | None) -> str | None:
    """The refusal for a Windows Drive `type` line over
    WINDOWS_DRIVE_TYPE_CHARS characters, else None."""
    if cmd.verb != "type" or mode != "drive" or resolve_platform(platform) != "windows":
        return None
    n = len(cmd.args.get("text", ""))
    if n <= WINDOWS_DRIVE_TYPE_CHARS:
        return None
    return (
        f"type of {n} characters refused: Windows Drive types at most {WINDOWS_DRIVE_TYPE_CHARS} "
        f"characters in one type line. Nothing was typed. Split the text into type lines of at most "
        f"{WINDOWS_DRIVE_TYPE_CHARS} characters each."
    )


def crop_png(frame, a):
    """`copy X Y W H`: that region of `frame` as a base64 PNG with its size,
    clipped to the frame, or None when nothing of it is inside."""
    try:
        img = Image.open(BytesIO(frame.jpeg))
        box = (max(0, a["x"]), max(0, a["y"]), min(img.width, a["x"] + a["w"]), min(img.height, a["y"] + a["h"]))
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            return None
        crop = img.crop(box).convert("RGB")
        buf = BytesIO()
        crop.save(buf, "PNG")
    except Exception:
        return None
    return dict(png=base64.b64encode(buf.getvalue()).decode("ascii"), width=crop.width, height=crop.height)


def _reported_name(name: str) -> str:
    """A client's held-key name as the gate names it: mouse_left -> mouse,
    ctrl -> control, alt -> option, win -> cmd, rightctrl -> control. A name
    normalize_key does not know stays as sent, lowercased."""
    k = name.strip().lower()
    if k.startswith("mouse"):
        return "mouse"
    return _unside(normalize_key(k) or k)


class WireGate(SafetyGate):
    def __init__(self, session, decider):
        self.s = session
        cfg = session.cfg
        live = session.mode != "dry-run"
        super().__init__(
            decider,
            live=live,
            confirm=self.ask,
            threshold=cfg.risk_threshold,
            timeout_s=cfg.risk_timeout_s,
            # risk_check = "off" only applies to dry runs. In background and
            # drive mode, sends, deletes, purchases, payments and credentials
            # are always risk-checked, whatever the config file says; they ask
            # first unless the user turned confirmations off in the app.
            mode=cfg.risk_check if not live else "mutating",
            confirmations=getattr(session, "confirmations", True),
            platform=getattr(session, "platform", None),
            fast_path=cfg.risk_fast_path,
        )

        self.held = session.held
        self.line = session.typed_line

    def reported_held(self) -> set[str]:
        """Keys the client says are down (client.state `held`), named as the
        gate names them (mouse_left is the mouse). The Windows and Linux
        clients send ctrl, alt and win, the gate's rules say control, option
        and cmd, so each name goes through normalize_key and loses its side
        (rightctrl is control). A report the gate cannot read counts as every
        modifier held."""
        names = self.s.state.get("held") or []
        if not isinstance(names, list) or not all(isinstance(k, str) for k in names):
            return set(MODIFIER_KEYS)
        return {_reported_name(k) for k in names}

    # The gate's own held set holds only keys it approved; the client
    # reports what is really down. After a desync (a reconnect with cmd
    # still down, the set cleared on Paused or Listening) either can miss a
    # key, so a key either one holds counts: `press delete` under a reported
    # cmd asks like `press cmd+delete`.
    def held_keys(self, held=()):
        return super().held_keys(set(held) | self.reported_held())

    def mouse_held(self, held=()):
        return super().mouse_held(set(held) | self.reported_held())

    asked_cmd = None  # the last command the user was asked about

    async def ask(self, cmd, verdict):
        s = self.s
        self.asked_cmd = s.cmd_id
        key = uuid.uuid4().hex
        await s.label("Waiting for you")
        # A floor on the target names what the line lands on: `press space
        # (button "Delete selected")`, `press #2 (button "OK" in dialog ...)`.
        target = (
            verdict.reason.removeprefix("target is ")
            if verdict.reason.startswith("target is ")
            else (verdict.reason if verdict.reason.startswith("the focused element") else "")
        )
        what = f"{cmd.raw} ({target})" if target else describe_command(cmd)
        # Credentials, a signature, a payment or a second send: say which, it
        # asks even with confirmations off.
        if verdict.force and verdict.reason != target:
            what += f" ({verdict.reason})"
        approved = await s.request(
            key,
            "confirm.request",
            60,
            confirm_id=key,
            cmd_id=s.cmd_id,
            summary=what + (" (held: " + ", ".join(sorted(self.held)) + ")" if self.held else ""),
            countdown_s=60,
        )
        await s.label("Working")
        return approved is True

    async def finalize(self, cmd, v):
        v = self.ordered_verdict(cmd, v)
        s = self.s
        await s.emit(
            "computer.safety.finished",
            cmd_id=s.cmd_id,
            outcome="block" if v.action == "deny" else v.action,
            risk=v.risk,
            reason=v.reason,
        )
        return await super().finalize(cmd, v)


class DryRunOnly(ValueError):
    """A scripted (fake:) planner asked to act outside dry-run."""

    MESSAGE = (
        "The Demo model is scripted and runs in dry-run only. "
        "Switch to Dry-run, or pick a real model for Background or Drive."
    )

    def __init__(self, message: str = MESSAGE):
        super().__init__(message)


# How the apps name each keyed vendor (Settings > Models).
VENDOR_NAMES = {
    "openrouter": "OpenRouter",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "gemini": "Gemini",
    "deepseek": "DeepSeek",
    "vercel": "Vercel AI Gateway",
    "typesafe": "Typesafe",
}


class MissingKey(ValueError):
    """The chosen model needs an API key that is not set (code `missing_key`).

    The message leads with "No key for <provider>." so it survives the Mac
    overlay's 40 characters."""

    def __init__(self, vendor: str, env: str, platform: str | None = None):
        """`platform`: the client's, from session.create (the Mac app sends none)."""
        self.vendor, self.env = vendor, env
        name = VENDOR_NAMES.get(vendor, vendor)
        if os.environ.get("FREEFALL_APP_KEYS") is not None:
            # Freefall.app started this brain (cli.APP_KEYS_ENV) and strips
            # inherited keys from it: a variable would never reach it.
            super().__init__(f"No key for {name}. Paste it in Settings > Models.")
        elif platform == "windows":
            # The Windows client has no settings screen. The brain keeps the
            # user's environment, and setx keeps the key for every later start.
            super().__init__(f"No key for {name}. Run setx {env} <your key> in a terminal, then start Freefall again.")
        elif platform == "linux":
            super().__init__(f"No key for {name}. Run export {env}=<your key>, then start Freefall from that terminal.")
        else:
            super().__init__(f"No key for {name}. Add it in Settings > Models, or export {env}=<your key>.")


SCRIPTED_VENDORS = {"fake"}


def scripted(spec: str | None) -> bool:
    """True for providers that replay a fixed script instead of looking at the screen."""
    return (spec or "").partition(":")[0].strip().lower() in SCRIPTED_VENDORS


class WireSink(Executor):
    def __init__(self, session, scripted=False):
        super().__init__(DryRunBackend(), session.clock)
        self.s = session
        # Set when a scripted planner drives this sink: its lines never leave dry-run.
        self.scripted = scripted
        self.clipboard_said = False
        self._mutation_id = None
        self.navigation: TabAction | BrowserRun | None = None
        # The brain's stop check (SessionBrain sets it): asked again after the
        # last await before a line is posted.
        self.stopping = lambda: False
        self.releasing = lambda: False
        self.time_left = lambda: 0.0

    @property
    def waiting_for_input_ack(self) -> bool:
        return self._mutation_id is not None and self.s.awaiting_receipt == self._mutation_id == self.s.cmd_id

    @contextmanager
    def bind_navigation(self, operation: TabAction | BrowserRun | None):
        """Only one verified local operation can own this run's wire commands."""
        if self.navigation is not None:
            raise RuntimeError("another navigation is already in progress")
        self.navigation = operation
        try:
            yield
        finally:
            self.navigation = None

    async def _trigger_receipt(self, item, frame, timeout_ms):
        """Cancel a local watch even when the model has already finished its stream."""
        s, key = self.s, item["cmd_id"]

        def revoked():
            return self.stopping() or s.frame_hold(frame) is not None or self.time_left() <= 0

        async def submit():
            # A stop, correction or hold can land between scheduling and sending.
            if revoked():
                return None
            s.sent_cmd_id = key
            return await s.request(key, "computer.commands", timeout_ms / 1000 + 2, cmds=[item])

        pending = asyncio.create_task(submit())
        reply = None
        try:
            while not pending.done():
                await asyncio.wait({pending}, timeout=0.05)
                if revoked():
                    return None
            reply = pending.result()
            return reply
        finally:
            if reply is None:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
                if s.sent_cmd_id == key:
                    with suppress(Exception):
                        await s.emit("watch.cancel", cmd_id=key)

    async def execute(self, cmd, frame):
        s = self.s
        if self.scripted and not s.scripted_ok(s.mode):
            return ExecResult(cmd, error="dry_run_only")
        if s.mode == "guide" and cmd.verb not in GUIDE_VERBS:
            # The brain refuses these first; this holds even if a caller skips it.
            return ExecResult(cmd, error="guide_mode: Guide never acts")
        if cmd.verb == "say":
            await s.emit("say", text=cmd.args["text"])
        if cmd.verb == "task":
            await s.publish_tasks()
        if s.local:
            s.sent_cmd_id = s.cmd_id  # runs here, in the brain: not withdrawn
            res = await super().execute(cmd, frame)
            if cmd.verb == "scroll" and res.error is None:
                s.last_scroll = (s.clock.now(), cmd.args["dx"], cmd.args["dy"])
            return res
        s.validate_mode(s.mode)
        if cmd.verb == "inspect":
            await s.emit("ink.draw", shape="rect", params=cmd.args, color="#4285ff", ttl_ms=1200)
        item = dict(
            cmd_id=s.cmd_id,
            line=cmd.raw,
            seq=frame.seq,
            frame_seq=frame.seq,
            mode=s.mode,
        )
        if point := target(cmd, frame):
            item["target"] = point
        if cmd.verb == "copy":
            # The picture is cut from the frame the model looked at, so it is
            # exactly what it asked for and nothing the client did not send.
            image = crop_png(frame, cmd.args)
            if image is None:
                return ExecResult(cmd, error="bad_command: nothing to copy in that region")
            item["image"] = image
        if cmd.verb in ELEMENT_REF_VERBS:
            if cmd.args.get("table") is None:
                return ExecResult(cmd, error="no element table")
            # The client resolves #N in this table and re-reads the element.
            item["element"] = dict(table=cmd.args["table"], n=cmd.args["el"])
            if cmd.args.get("ax_only"):
                # The line took the gate's fast path: no click or keys at the
                # element's centre if AX focus fails (ax_focus_failed).
                item["ax_only"] = True
        if cmd.args.get("confirmed"):
            # The user said yes to this line: the client types into a
            # password field only then.
            item["confirmed"] = True
        if "shortcut_title" in cmd.args:
            if not s.checks_menu_shortcuts(s.mode) or cmd.verb != "press" or self.navigation is not None:
                return ExecResult(cmd, error="shortcut_unavailable")
            item["shortcut_title"] = cmd.args["shortcut_title"]
        decided = s.clock.now()
        await s.label("Working")
        if cmd.verb in CONTACT or "_hold_at" in cmd.args:
            await wait_for_mapping(s.ring, frame)
        if self.stopping():
            # A stop or interrupt landed while the label went out: post nothing.
            return ExecResult(cmd, error=STOPPED_BEFORE_SEND)
        if cmd.verb != "release" and not self.releasing() and s.frame_hold(frame) is not None:
            # A hold can arrive during the gate, confirmation or label. Even
            # after recovery this line still belongs to its pre-hold frame.
            return ExecResult(cmd, error=s.held_message())
        if stale(cmd, frame, s.ring.newest(), s.clock.now()):
            return ExecResult(cmd, error="stale_target")
        operation = self.navigation
        if isinstance(operation, BrowserRun):
            binding = operation.binding(cmd, s.cmd_id)
            if binding is None:
                return ExecResult(cmd, error=STOPPED_BEFORE_SEND)
            item["browser"] = binding
        elif isinstance(operation, TabAction):
            if not operation.accepts(cmd) or frame.seq != operation.seq or not operation.current():
                return ExecResult(cmd, error=STOPPED_BEFORE_SEND)
            if operation.query_id:
                item["tab_query_id"] = operation.query_id
            operation.cmd_id = s.cmd_id
            operation.sent_seq = s.ring.seq
        trigger = cmd.verb in {"watch_until", "watch_notify"}
        if trigger:
            spec = parse_trigger(cmd.raw)
            if (
                not s.supports_trigger()
                or operation is not None
                or self.held.keys
                or self.held.button
                or not spec
                or (spec["on_match"] == "pause") != (cmd.verb == "watch_until")
            ):
                return ExecResult(cmd, error="watch_unavailable")
            duration = min(spec["timeout_ms"], int(self.time_left() * 1000))
            if duration < 500:
                return ExecResult(cmd, error="watch_timeout")
            spec["timeout_ms"] = duration
            item["line"] = "watch_until " + json.dumps(spec, separators=(",", ":"))
        self._mutation_id = s.cmd_id if cmd.verb in MUTATING else None
        try:
            if trigger:
                reply = await self._trigger_receipt(item, frame, duration)
                if s.sent_cmd_id != item["cmd_id"]:
                    return ExecResult(cmd, error=STOPPED_BEFORE_SEND)
            else:
                s.sent_cmd_id = s.cmd_id
                reply = await s.request(s.cmd_id, "computer.commands", 30, cmds=[item])
        finally:
            self._mutation_id = None
        if reply is None:
            # Sent, and the app never answered: it may have run. The planner is
            # told that, not "it failed", so it checks the screen instead of
            # repeating a click that already happened.
            return ExecResult(cmd, error=NO_ACKNOWLEDGEMENT)
        if isinstance(operation, TabAction):
            # A tab grant is single-use. Never pass a refusal into a generic
            # retry path, even if it resembles a field or focus error.
            operation.verified = operation.acknowledged(reply)
            if not operation.verified:
                error = "tab_selection_unverified" if operation.query_id else "app_open_unverified"
                return ExecResult(cmd, error=error)
        elif not isinstance(reply, dict) or reply.get("ok") is not True:
            error = reply.get("error") if isinstance(reply, dict) else None
            if error == AX_UNCERTAIN:
                return ExecResult(cmd, error=error, posted_client_t=_posted_time(reply.get("at")))
            return ExecResult(cmd, error=error or "refused by the app")
        elif isinstance(operation, BrowserRun) and not operation.acknowledge(reply):
            return ExecResult(cmd, error="browser_unverified")
        if trigger:
            observed = reply.get("observed")
            expected = "paused" if cmd.verb == "watch_until" else "matched"
            if not isinstance(observed, dict) or observed.get("watch") != expected:
                return ExecResult(cmd, error="watch_unverified")
        if cmd.verb in MUTATING:
            acked = s.clock.now()
            s.acted.append((acked, cmd.verb, cmd.raw))
            s.action_times.append(
                dict(
                    line=cmd.raw,
                    frame_t=frame.t,
                    decided_t=decided,
                    posted_t=client_to_session(reply.get("at"), s.ring.newest()),
                    acked_t=acked,
                )
            )
        if cmd.verb == "copy" and s.mode != "dry-run" and not self.clipboard_said:
            # The picture replaced whatever the user had copied: say so, once per task.
            self.clipboard_said = True
            await s.emit("say", text=CLIPBOARD_NOTICE)
        if cmd.verb == "scroll":  # "again" / "a little more" repeat it (instant.py)
            s.last_scroll = (s.clock.now(), cmd.args["dx"], cmd.args["dy"])
        result = ExecResult(cmd, posted_t=s.clock.now(), posted_client_t=_posted_time(reply.get("at")))
        observed = reply.get("observed")
        if cmd.verb == "open" and isinstance(observed, dict) and observed.get("open") in OPEN_KINDS:
            result.opened_kind = observed["open"]
        if cmd.verb == "open" and s.mode == "drive" and isinstance(observed, dict):
            display = observed.get("opened_app")
            if isinstance(display, str) and display.isprintable() and len(display) <= 256:
                result.opened_app = display
        return result


# Client refusals the planner can work around. Nothing was posted for any of
# them, so another turn is safe. A safety denial, a failed post or anything
# unknown still stops the task. Drive only recovers from a menu lookup
# that failed before the first key could go down.
# What a client's `observed.open` may say an `open` opened (docs/PROTOCOL.md).
OPEN_KINDS = frozenset({"app", "folder", "url", "draft"})

RECOVERY_HINTS = {
    "watch_unavailable": "This window does not support a local trigger. Do not repeat the watch. Check the latest view.",
    "shortcut_unavailable": "The intended shortcut could not be verified in this window. No keys were sent. "
    "Do not repeat it or try different keys. Use a visible control in the current window instead.",
    "no_target_app": 'no app is receiving input yet. Write open "App name" for the app you need, or click '
    "inside one of its windows first; system-wide shortcuts such as Spotlight do not work here.",
    "open_not_found": "no app or folder has that name on this computer. Use the exact app name, or do the job "
    "in an app that is already open.",
    "off_target_app": "this session is limited to one app, so another app or a folder cannot be opened. Do the "
    "task inside the shared app, or tell the user with say what you need them to share.",
    "element_disabled": "that element is disabled right now. Look at the screenshot for what must happen first.",
    "off_target_element": "that element is not in the app you are working in. Use the elements listed this turn.",
    "background_focus": "focusing that element would bring its app to the front, which Background mode never "
    "does. Click it by its position, or type into it with type #N; for a password field, click it, then type "
    '(type "text", not type #N); if it really needs focus, say so with say and ask the user to switch to Drive '
    "mode.",
    # Windows, Background mode: refused before anything was sent to the app.
    "element_no_press": "that control has no press action, so nothing was pressed. Click it by its position, use "
    "another listed element that leads to the same place, or say so with say.",
    "element_read_only": "that field cannot be written to, so nothing was typed. Look for another way to change it, "
    "or say so with say.",
    "background_drag": "the mouse button cannot be held down in Background mode on Windows, so nothing was drawn, "
    "selected or moved. Use the listed elements, menus or single keys instead, or say so with say.",
}
# The Windows client says these as bad_command, before it sends anything.
WINDOWS_REFUSALS = {
    "bad_command: element has no press action": "element_no_press",
    "bad_command: the field is read-only": "element_read_only",
    "bad_command: could not read the current field value": "element_read_only",
    "bad_command: no point for the click": "background_drag",
}
MAX_RECOVERIES = 2  # refusals in a row before the task stops
FOCUS_REPORT_LAG_S = 1.2  # a client.state this long after a focus move reflects it


def _cmd_serial(cmd_id) -> int:
    """c_000000000012 -> 12; 0 for anything else (no command run yet)."""
    if isinstance(cmd_id, str) and cmd_id.startswith("c_") and cmd_id[2:].isdigit() and len(cmd_id) <= 24:
        return int(cmd_id[2:])
    return 0


def recoverable(error, mode):
    """The planner hint for a client refusal it may recover from, else None."""
    if mode == "drive" and error == "shortcut_unavailable":
        return RECOVERY_HINTS[error]
    if not isinstance(error, str) or mode not in ("background", "dry-run"):
        return None
    code = next((code for text, code in WINDOWS_REFUSALS.items() if error.startswith(text)), error.split(":")[0])
    return RECOVERY_HINTS.get(code.strip())


def in_parts(cmd):
    """The Windows app sends these as several messages and looks for another
    window over the point before each, so a refused one may be half done. A
    text with a Return or Tab in it may be sent the same way."""
    return (
        cmd.verb in ("click", "double", "drag")
        or (cmd.verb == "scroll" and cmd.args["dx"] and cmd.args["dy"])
        or (cmd.verb == "type" and any(c in cmd.args["text"] for c in "\n\r\t"))
    )


def covered(error, cmd, session):
    """The feedback for a Background line the Windows app refused because
    another window is in front there, else None. Not for a drag, which may have
    let go in the wrong place. The Mac app says "off_target_window: ..." for other causes."""
    if error != "off_target_window" or session.mode != "background" or session.platform != "windows":
        return None
    if cmd.verb == "drag":
        return None
    instead = (
        "Use a listed element (press #N, type #N) where there is one: that works behind other windows. "
        "If there is none, ask the user with say to bring the window back."
    )
    if in_parts(cmd):
        return (
            f"{cmd.raw} was refused: another window is over that place. It may have been partly done, so look at "
            f"the new screenshot before you try again. {instead}"
        )
    return f"{cmd.raw} did not run: another window is in front there, or the app's window is minimized. {instead}"


def held_back(error, session, frame):
    """A line that did not run because the client holds its pictures: the brain
    kept it, or the client refused it while the window was out of view."""
    return isinstance(error, str) and (
        error.startswith("held:")
        or (error in ("stale_target", "off_target_window") and session.frame_hold(frame) is not None)
    )


def posted_nothing(error, cmd, session):
    """A refusal after which the app has surely done nothing. Not for a place
    that changed while the model thought (stale_target): three of those in a
    row, beside a blinking caret, must not end the task as refused."""
    if error == "off_target_window" and in_parts(cmd):
        return False
    return held_back(error, session, None) or bool(covered(error, cmd, session) or recoverable(error, session.mode))


def _posted_time(at):
    return float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at) else None


def client_to_session(at, frame):
    """A client-clock time on the session clock, offset by the newest frame
    (its client timestamp vs when it reached the brain; on loopback the
    upload time, a few ms, is the error). None without both."""
    client_ts = frame.meta.get("client_ts") if frame is not None else None
    if not isinstance(at, (int, float)) or not isinstance(client_ts, (int, float)):
        return None
    return at + (frame.t - client_ts)


class SessionBrain(Brain):
    recording: Recording | None = None
    _recoveries = 0
    _refused_line = None  # the last action line, when the client refused it
    stops_on_refused_line = False  # _dispatch below stops or recovers on each line

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if isinstance(self.executor, WireSink):
            self.executor.stopping = self._stopping
            self.executor.releasing = lambda: self._releasing
            self.executor.time_left = lambda: self._run_deadline - self.clock.now()

    def _may_have_sent(self, cmd, error):
        """A line the Windows app refused for another window in front, after
        it may have sent part of it (a Return in a typed text can have gone
        out): a send in it counts as sent, so the next send there asks."""
        if super()._may_have_sent(cmd, error):
            return True
        return bool(covered(error, cmd, self.executor.s)) and in_parts(cmd)

    async def _fresh_after_input(self, frame, *, uncertain=False):
        """A later JPEG can still contain pixels captured before the input."""
        s = self.executor.s
        posted = self._last_dispatch_client_t
        if posted is None:
            return False
        # A normal key ACK can arrive after its first reaction. An uncertain
        # AX click requires a new capture following the timeout itself.
        seen, start = (s.ring.seq, s.clock.now()) if uncertain else (frame.seq, self._last_dispatch_t)
        if start is None:
            return False

        def received(candidate):
            # An AX timeout is ambiguous. If this client sends metadata, use
            # the full recovery deadline rather than guess when it runs late.
            return candidate.seq > seen and (not frame.meta.get("meta_received") or candidate.meta.get("meta_received"))

        try:
            async with asyncio.timeout(5):
                while not self.killswitch.stopped:
                    f = await s.ring.wait_for(received, 5)
                    if f is None or s.frame_hold(frame) or s.frame_hold(f):
                        return False
                    seen = f.seq
                    await s.ring.wait_metadata(f, frame)
                    if "captured" in frame.meta and "captured" not in f.meta:
                        continue
                    if (
                        s.frame_hold(frame)
                        or s.frame_hold(f)
                        or f.meta.get("hold_generation", 0) != frame.meta.get("hold_generation", 0)
                        or (uncertain and mapping_changed(frame, f))
                    ):
                        return False
                    if shows_after(f, start, posted) and f is s.ring.newest():
                        return True
        except TimeoutError:
            pass
        return False

    def frontmost_app(self):
        """The client's last report (client.state); None in Private mode when
        another app is in front, or before the first report."""
        name = self.executor.s.state.get("frontmost_app")
        return name if isinstance(name, str) else None

    def notes_app(self):
        """The target app when the session has one (input goes only there),
        else the app the client reports in front."""
        return self.executor.s.target_app or self.frontmost_app()

    def clicks_keep_app(self):
        """Keys go to the target's process whatever a click hits: Background
        mode with a target app, or Private capture (Drive posts keys to the
        target's pid there). In Drive with Screen capture, or without a
        target, keys follow the app in front or the app last pointed at, and a
        click on a covered part of a window moves them."""
        s = self.executor.s
        return bool(s.target_app) and (s.mode == "background" or bool(s.private_capture))

    async def front_bundle(self):
        """The bundle id the client reports for the app input goes to
        (client.state `frontmost_bundle`: in Private mode the target's, only
        while it is in front). Trusted only from a report whose focus was read
        after the last command this session sent finished (`after_cmd` is that
        command): an older one may name Notes while a scroll since sent keys
        to Slack (a move or scroll does not mark focus as moved). No report
        that fresh: None, and Return asks."""
        s = self.executor.s
        bundle = s.state.get("frontmost_bundle")
        if not isinstance(bundle, str) or len(bundle) > 255 or self.client_focus() is None:
            return None
        focus = s.state.get("ax_focus")
        if not isinstance(focus, dict) or _cmd_serial(focus.get("after_cmd")) != s.serial:
            return None
        return bundle

    def _note_focus_moved(self):
        # Kept on the session, not this brain: each task (and each Insert)
        # gets a new brain, and the client's report may predate any of them.
        super()._note_focus_moved()
        s = self.executor.s
        s.focus_moved_t = self._focus_moved_t
        s.focus_moved_serial = s.serial

    def client_focus(self):
        """The focused element of the target app (the frontmost app without
        one) from the client's last client.state `ax_focus`: {role, title,
        context?}, where context is the title and text of the dialog around
        it. Untrusted app text, read only by the safety gate.

        None when the report may predate the last line that moved focus.
        `after_cmd` names the last command the client had run when it started
        reading focus; a focus-moving line with a later id makes the report
        stale however recently it arrived (a slow read reports old focus).
        A report without `after_cmd` counts only before any line moved focus.
        Also, a report counts only once it arrived FOCUS_REPORT_LAG_S after
        that line ran."""
        s = self.executor.s
        if getattr(s, "state_t", 0.0) < getattr(s, "focus_moved_t", 0.0) + FOCUS_REPORT_LAG_S:
            return None
        f = s.state.get("ax_focus")
        if not isinstance(f, dict):
            return None
        after = _cmd_serial(f.get("after_cmd"))
        if after < getattr(s, "focus_moved_serial", 0) or after > s.serial:
            # Older than the last focus move, or naming a command this
            # session never sent (c_999999999999): not a report to trust.
            return None
        role, title, context = (_clean_text(f.get(k)) for k in ("role", "title", "context"))
        if not role:
            return None
        el = {"role": role[:64]}
        if title:
            el["title"] = title
        if context:
            el["dialog"] = context
        return el

    async def _start_cmd(self, cmd, frame):
        s = self.executor.s
        s.serial += 1
        s.cmd_id = f"c_{s.serial:012d}"
        # Where the line will act, so the overlay can fly there while the gate
        # decides (feedback only: nothing is posted before the gate allows it,
        # and a denied or stopped line never reaches the client).
        preview = target(cmd, frame) if cmd.verb in MUTATING and cmd.verb != "copy" and s.mode != "guide" else None
        if preview:
            await s.emit("computer.safety.started", cmd_id=s.cmd_id, target=preview, frame_seq=frame.seq)
        else:
            await s.emit("computer.safety.started", cmd_id=s.cmd_id)
        return preview

    async def _start_retry(self, cmd, frame) -> None:
        await self._start_cmd(cmd, frame)

    async def dispatch_tab(self, action: TabAction, frame, index: int, element=None):
        """Run one tab command through the ordinary gate with its verified AX target."""
        if self.elements:
            self._bind_table(self.elements.for_frame(frame.width, frame.height), frame.seq)
        now = self.clock.now()
        cmd = action.command
        timing = ActionTiming(1, index, cmd.raw, frame.t, now, now, now, now)
        with self.executor.bind_navigation(action):
            if element is None:
                await self._dispatch(cmd, timing, frame)
                return
            plan = self._plan(cmd)
            plan["targets"].append(element)
            assessment = asyncio.create_task(self.gate.assess(cmd, frame, f"Task: {self.task}", **plan))
            try:
                await self._dispatch(cmd, timing, frame, assessment, plan)
            finally:
                assessment.cancel()

    async def _dispatch(self, cmd, timing, frame, assessment=None, plan=None):
        if cmd.verb == "point" or self.refuses(cmd):
            # Not sent to the client: the pointer lane returns lines, and each
            # one comes back through this method (cmd id, gate, client ack).
            # Guide mode refuses acting lines before they get a command id.
            return await Brain._dispatch(self, cmd, timing, frame, assessment, plan)
        s = self.executor.s
        if (self.interrupted.is_set() or self.killswitch.stopped) and not self._releasing:
            self._not_run(cmd)
            if assessment:
                assessment.cancel()
            return
        if self.refuses_draw(cmd, timing, assessment):
            return  # over a limit or not drawable on this client: no command id, the run goes on
        if self.skips_past_stroke_limit(cmd, timing, assessment):
            return  # past this turn's mouse-drawing limit: no command id, the run goes on next turn
        if self.refuses_long_type(cmd, timing, assessment):
            return  # too long for Windows Drive: no command id, the model splits it next turn
        if not s.local:
            sync_held(self.executor.held, s.state.get("held", []))
        preview = await self._start_cmd(cmd, frame)
        try:
            await super()._dispatch(cmd, timing, frame, assessment, plan)
        finally:
            if preview and s.sent_cmd_id != s.cmd_id:
                # It showed where it would act but never went out (blocked,
                # declined, stale target, repeat guard, stopped): the client
                # takes the overlay back instead of leaving it on that target.
                with suppress(Exception):
                    await s.emit("computer.safety.finished", cmd_id=s.cmd_id, withdrawn=True)
        timing.extra["cmd_id"] = s.cmd_id
        await self.report(timing)
        if timing.extra.get("repeat_skipped") and self._refused_line == cmd.as_written:
            # The app refused this same line last time: skipping it now and
            # taking the `done` after it would end the task as if it had run.
            self._done_summary = None
            self.killswitch.trigger("command failed or denied")
            return
        if timing.extra.get("repeat_skipped") or timing.extra.get("skipped"):
            # The repeat guard skipped it, or a stop landed while it was gated
            # and it was never sent: the stop or interrupt already in force
            # decides what happens next.
            return
        error = timing.extra.get("error")
        if error and (cmd.verb in draw.ALL_DRAW_VERBS or cmd.verb == "inspect"):
            # A drawing the client could not show (over a password field, too
            # many on screen, drawing paused), or an inspect the client failed:
            # the model gets the feedback line, nothing was acted on, the run
            # goes on. Interrupting here dropped the turn's `done` (public #938).
            return
        if error or timing.extra.get("verdict") == "deny":
            self._done_summary = None
            # A previous click may have succeeded. Its screen cannot verify the refused step.
            self._refused_turn = True
            self._refused_line = cmd.as_written
            if (
                self._turn_actions
                and self._turn_actions[-1] == cmd.as_written
                and self.gate.asked_cmd != s.cmd_id
                and posted_nothing(error, cmd, s)
            ):
                # Trying it again is no repeat. A line the user had to approve
                # still is: on a screen that stays the same they are not asked
                # a third time.
                self._turn_actions.pop()
            self.interrupt("command rejected")
            if self.executor.navigation is not None:
                return  # One AX grant, no planner recovery or second attempt.
            if held_back(error, s, frame):
                pass  # the next turn waits for the pictures, at most frames_held_max_s
            elif (
                error == AX_UNCERTAIN
                and s.mode == "background"
                and resolve_platform(s.platform) == "macos"
                and s.sent_cmd_id == s.cmd_id
                and self._turn_no > 0
                and cmd.verb in {"click", "el_press"}
                and cmd.args.get("count", 1) == 1
                and cmd.args.get("button", "left") == "left"
                and not self._sent
                and not self.gate.held
                and self._recoveries < MAX_RECOVERIES
            ):
                # AXPress can time out even if the app applied it. Drop the tail,
                # keep the repeat guard armed and let the acting planner see the
                # result. Never turn this into a click fallback or a "not sent".
                self._recoveries += 1
                self._refused_may_have_run = True
                self._review.unconfirmed_click(cmd, self._turn_no, self._hit)
                if not await self._fresh_after_input(frame, uncertain=True):
                    self.killswitch.trigger("no fresh frame for the unconfirmed click")
            elif error == "stale_target":
                if cmd.verb in {"click", "double", "el_press", "el_focus"}:
                    self.feedback.append(
                        "Check the new screen for the intended control and any change in focus or selection. "
                        "Do not repeat the old coordinates. If the intended field is already focused in the "
                        "target window, keep its selection. If you cannot confirm the target, do not type."
                    )
                if not await s.ring.wait_for(lambda f: f.seq > frame.seq, 5):
                    self.killswitch.trigger("no fresh frame")
            elif (why := covered(error, cmd, s)) and self._recoveries < MAX_RECOVERIES:
                self._recoveries += 1
                self.feedback.append(why)
                self._refused_may_have_run = in_parts(cmd)
                seen = s.ring.newest()
                if in_parts(cmd) and not await s.ring.wait_for(lambda f: f.seq > seen.seq, 5):
                    self.killswitch.trigger("no fresh frame")
            elif (hint := recoverable(error, s.mode)) and self._recoveries < MAX_RECOVERIES:
                # The client refused the line and posted nothing: tell the
                # planner why and let it try another way on the next turn.
                self._recoveries += 1
                self.feedback.append(f"{cmd.raw} did not run ({error.split(':')[0]}): {hint}")
            else:
                self.killswitch.trigger(timing.extra.get("stop_reason") or "command failed or denied")
        elif cmd.verb == "note":
            await s.publish_tasks()
        elif cmd.verb in MUTATING:
            self._recoveries = 0
            self._refused_line = None
            if "shortcut_title" in cmd.args and not cmd.args.get("ax_selection"):
                if not await self._fresh_after_input(frame):
                    self.killswitch.trigger("no fresh frame after shortcut")
                    return
                self.feedback.append(
                    f"Check the effect of {cmd.as_written} on this screen. Verify the expected control and focus "
                    "before continuing. If missing, use a visible control instead of repeating the shortcut."
                )
            if self.recording is not None and timing.extra.get("verdict") in ("allow", "confirm"):
                hit = None
                if cmd.verb in COORD_VERBS:
                    x, y = ("x1", "y1") if cmd.verb == "drag" else ("x", "y")
                    hit = self._hit(cmd.args[x], cmd.args[y])
                self.recording.acknowledge(cmd, hit)

    def refuses_long_type(self, cmd, timing, assessment) -> bool:
        """A Windows Drive `type` line over WINDOWS_DRIVE_TYPE_CHARS is refused
        before it gets a command id or reaches the gate. The rest of the turn
        is skipped (a Return after it must not submit half a text) and the
        model is told to split the line; refused too often in a row, the task
        stops, as for a client refusal."""
        s = self.executor.s
        why = type_too_long(cmd, s.mode, s.platform)
        if why is None:
            return False
        self._not_run(cmd)
        if assessment is not None:
            assessment.cancel()
        timing.dispatched_t = self.clock.now()
        timing.extra["verdict"] = "deny"
        timing.extra["type_too_long"] = True
        self.confirmed.append(f"type ({len(cmd.args['text'])} characters) (refused: too long for Windows Drive)")
        self.print(f"  REFUSED type of {len(cmd.args['text'])} characters: over {WINDOWS_DRIVE_TYPE_CHARS}")
        self._log("type_too_long", chars=len(cmd.args["text"]))
        self._finish_timing(timing)
        self._done_summary = None
        self._refused_turn = True
        self.interrupt("command rejected")
        if self._recoveries < MAX_RECOVERIES:
            self._recoveries += 1
            self.feedback.append(why)
        else:
            self.killswitch.trigger("command failed or denied")
        return True

    async def report(self, timing):
        cmd_id = timing.extra.get("cmd_id")
        if cmd_id is None:
            # Refused in the brain before it got a command id (a system
            # shortcut in Background mode, guide mode, a drawing past its
            # limit): the client never ran it, so there is nothing to time.
            # Outside dry-run such a line still gets an app-response watcher,
            # and report_updates used to crash the task here (public #1226).
            return
        c = timing.clocks()
        await self.executor.s.emit(
            "clock.report",
            cmd_id=cmd_id,
            obs=c["observation"],
            net=c["transport"],
            inf=c["inference"],
            line=c["line"],
            disp=c["dispatch"],
            app=c["app_response"],
            fb=c["feedback"],
        )

    async def report_updates(self):
        """Re-send clocks that gained app response or feedback since."""
        for t in self.timings:
            if t.app_response_t is not None and t.extra.get("reported") != (
                t.app_response_t,
                t.feedback_t,
            ):
                await self.report(t)
                t.extra["reported"] = (t.app_response_t, t.feedback_t)

    async def _turn(self, turn):
        s = self.executor.s
        menu = None
        if self.cfg.menu_shortcuts and "ax.shortcuts" in s.capabilities and not self._stopping():
            # The same app can switch documents, selections or sheets. Scope
            # its hints to this observation, never to the warm system prompt.
            menu = shortcuts.menu_hint(await shortcuts.lookup(s, s.ring.newest())) or (
                "No current menu bindings were verified. Use visible controls for this window."
            )
            self.hints.append(menu)
            self.private_hints.append(menu)
        try:
            result = await super()._turn(turn)
        finally:
            if menu is not None:
                self.hints.remove(menu)
                self.private_hints.remove(menu)
        await self.report_updates()
        return result

    async def run(self, task):
        result = await super().run(task)
        await self.report_updates()
        return result

    async def raw(self, lines, *, navigation: BrowserRun | None = None, menu_title: str | None = None):
        frame = self.ring.newest()
        if not frame or not lines:
            raise ValueError("need a frame and at least one command")
        if any(not isinstance(line, str) for line in lines):
            # A batch is text. Refuse a number or a null here, where the caller
            # can see which of its lines was not a string, instead of letting the
            # line parser fail with an AttributeError deep in the call.
            raise ValueError("invalid command batch: every line must be a string")
        if len(lines) > MAX_ACT_LINES:
            # Refused before any line is parsed or posted: running only the first
            # few and reporting on them would make the caller retry the batch and
            # repeat what already ran.
            raise ValueError(
                f"invalid command batch: {len(lines)} lines; one act call takes at most {MAX_ACT_LINES} and none ran"
            )
        # The table read for this frame, as a planner turn waits for it
        # (BrainLoop._turn): the client sends it just after the frame.
        # A bound browser open addresses a bundle, never an element or screen
        # point. No late AX table can change its target. Keep the normal gate.
        browser_open = navigation is not None and navigation.plan.receipts[0] in ("url", "app")
        table = None
        if self.elements:
            table = (
                self.elements.for_frame(frame.width, frame.height)
                if browser_open
                else await self.elements.wait_for(frame.seq, frame.width, frame.height)
            )
        self._bind_table(table, frame.seq)
        commands = [parse_line(line, width=frame.width, height=frame.height, elements=self.table) for line in lines]
        if any(not isinstance(c, Command) or "\n" in line or "\r" in line for c, line in zip(commands, lines)):
            raise ValueError("invalid command batch")
        if menu_title is not None:
            if len(commands) != 1 or commands[0].verb != "press" or navigation is not None:
                raise ValueError("a menu binding requires one key chord")
            commands[0].args["shortcut_title"] = menu_title
        self.task = "Direct commands"
        # The gate names what a pixel click lands on from this table (a
        # password field, a Pay button), as in a model turn.
        # Keys an earlier act holds down turn these lines into chords, as in a turn.
        self._planned_held = set(self.gate.held)
        with self.acting(), self.executor.bind_navigation(navigation):
            try:
                for i, cmd in enumerate(commands, 1):
                    if self.elements and not browser_open:
                        # The gate names what a pixel click lands on from this
                        # table (`_plan`, then the name and dialog floors). A
                        # direct command has no task words for the offline
                        # decider to score, so without it a click on Send ran
                        # as an ordinary click (public #1573). Each line reads
                        # the table for the newest frame: an earlier line of
                        # the batch may have opened a dialog.
                        newest = self.ring.newest() or frame
                        table = await self.elements.wait_for(newest.seq, frame.width, frame.height)
                        self._bind_table(table, newest.seq)
                    t = self.clock.now()
                    await self._dispatch(cmd, ActionTiming(1, i, cmd.raw, frame.t, t, t, t, t), frame)
                    last = self.timings[-1].extra
                    if self.interrupted.is_set() or last["verdict"] == "deny" and not last.get("soft"):
                        break
            finally:
                # MCP act, Live act and Insert end here, and the caller then goes
                # back to Listening: never leave the mouse button down.
                await self._let_go_bounded("direct commands ended")
        return self.confirmed

    async def _release_after_stalled_move(self):
        """The move back stalled: send `release mouse` without waiting for
        its acknowledgement. The client runs lines in order, so the button
        goes up after the move, where it went down."""
        s = self.executor.s
        frame = self.ring.newest()
        if s.local or frame is None:
            return
        s.serial += 1
        s.cmd_id = f"c_{s.serial:012d}"
        item = dict(cmd_id=s.cmd_id, line="release mouse", seq=frame.seq, frame_seq=frame.seq, mode=s.mode)
        await s.emit("computer.commands", cmds=[item])
