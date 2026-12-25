"""Session-only routine lookup and gated replay. The client owns its local files."""

from __future__ import annotations

import re
import uuid

from ..brain.loop import RunResult
from ..clock import ActionTiming
from ..commands import element_name
from ..tasks.routines import Routine, RoutineError
from ..tasks.skills import Skill
from ..typed_text import remember
from .dispatch import recoverable
from .local_controls import (
    Control,
    clear_table,
    control as control,
    response_seen,
    safe_target,
    state,
    typed_value,
    verify_table,
)


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


MAX_ROUTINES = 32


def catalog(data: dict) -> dict[str, Routine]:
    rows = data.get("routines")
    if not isinstance(rows, list):
        raise RoutineError("routines: expected a list of named routines")
    if len(rows) > MAX_ROUTINES:
        raise RoutineError(f"routines: at most {MAX_ROUTINES} named routines (this set has {len(rows)})")
    result = {}
    first: dict[str, int] = {}
    for position, row in enumerate(rows, 1):
        where = f"routine {position}"
        if not isinstance(row, dict) or set(row) != {"name", "plan"}:
            raise RoutineError(f"{where}: expected exactly name and plan")
        name = row["name"]
        if not isinstance(name, str) or not name.isprintable() or not _key(name):
            raise RoutineError(f"{where}: the name must be printable text with at least one word")
        if len(name) > 80:
            raise RoutineError(f"{where}: the name is {len(name)} characters; at most 80")
        key = _key(name)
        if key in first:
            raise RoutineError(f"{where} ({name!r}): the name is already used by routine {first[key]}")
        first[key] = position
        result[key] = Routine.read(row["plan"], where=f"{where} ({name!r})")
    return result


_INVOKE = re.compile(r"(?:run\s+|运行(?:技能)?\s*)(.+)", re.I | re.S)
_MANAGE = re.compile(r"(记住为|保存为技能|忘记技能|删除技能|列出技能|查看技能)\s*(.*)", re.S)
_BOUND_TITLE = "（使用临时搜索词）"


def title(text: str, routine: Routine | None = None) -> str:
    """Titles are persistent, so never put a bound value in them."""
    if routine is not None and not isinstance(routine, Skill):
        return text
    invocation = _INVOKE.fullmatch(text.strip())
    if invocation and re.search("[:：]", invocation[1]):
        return re.split("[:：]", text, maxsplit=1)[0].strip() + _BOUND_TITLE
    return text


def local_candidate(routine: Routine, result: RunResult | None) -> Routine | None:
    # Checkboxes carry an expected state which a bare "press" cannot express.
    # A failed or handed-off direct click never teaches a partial workflow.
    if isinstance(routine, Control) and routine.expected is None and result and result.status == "done":
        return routine
    return None


def offer(session, routine: Routine | None) -> None:
    # Only the app which launched this session can create a session skill.
    # Drop the original query immediately; a saved search always needs a new one.
    session._skill_candidate = None
    if (
        routine is not None
        and session.owner
        and session.private_capture
        and session.live is None
        and not session.guard_tripped()
        and routine.target == session.target_app
    ):
        try:
            session._skill_candidate = Skill.save("会话技能", routine)
        except RoutineError:
            pass  # a successful task need not be eligible for reuse


async def manage(session, text: str) -> bool:
    """An explicit local management request, never a planner instruction."""
    parsed = _MANAGE.fullmatch(text.strip().removesuffix("。"))
    if not parsed:
        return False
    session.idle()
    if not session.owner or not session.private_capture or session.live is not None or session.guard_tripped():
        raise RoutineError("请在本机应用的单应用隐私模式下管理会话技能。")
    action, name = parsed[1], parsed[2].strip()
    key = _key(name)
    skills = {k: s for k, s in session.routines.items() if isinstance(s, Skill)}
    if action in ("查看技能", "列出技能"):
        if name:
            raise RoutineError("请单独输入「列出技能」。")
        message = "、".join(s.name + ("：搜索词" if s.parameterized else "") for s in skills.values())
        message = "当前会话技能：" + (message or "暂无")
    elif action in ("删除技能", "忘记技能"):
        if key not in skills:
            raise RoutineError("没有这个会话技能。")
        del session.routines[key]
        message = "已移除会话技能。"
    else:
        candidate = getattr(session, "_skill_candidate", None)
        if not candidate or candidate.target != session.target_app:
            raise RoutineError("上一个任务没有可安全复用的控件步骤。")
        if key in session.routines or len(session.routines) >= MAX_ROUTINES:
            raise RoutineError("技能名称重复或已达到会话上限。")
        skill = Skill.save(name, candidate)
        session.routines[key] = skill
        session._skill_candidate = None
        example = f"运行 {name}" + ("：搜索词" if skill.parameterized else "")
        message = f"仅在当前会话保存。输入「{example}」预览并执行。"
    await session.emit("say", text=message)
    return True


def match(routines: dict[str, Routine], text: str, *, exact: bool = False) -> Routine | None:
    call = _INVOKE.fullmatch(text.strip())
    if not call:
        return None
    body = call[1].strip()
    # Registered names containing ':' take precedence to preserve existing UI shortcuts.
    name = _key(body)
    if exact:
        if text.strip().startswith("运行") or isinstance(routines.get(name), Skill):
            return None
        return routines.get(name)
    if name not in routines:
        body = body.removesuffix(".").removesuffix("。")
        name = _key(body)
    routine = routines.get(name)
    if routine is not None:
        if text.strip().startswith("运行") and not isinstance(routine, Skill):
            # A Chinese skill invocation must never silently reuse a saved value
            # or bypass the skill preview via a legacy registered routine.
            routine = Skill.save(body, routine)
        return routine.bind(None) if isinstance(routine, Skill) else routine
    parts = re.split("[:：]", body, maxsplit=1)
    if len(parts) == 1:
        if (
            text.strip().startswith("运行技能")
            or body.endswith(_BOUND_TITLE)
            or any(
                name.startswith(key + " ") and (isinstance(item, Skill) or text.strip().startswith("运行"))
                for key, item in routines.items()
            )
        ):
            raise RoutineError("请用「列出技能」检查名称，并用冒号指定搜索词。")
        return None
    source = routines.get(_key(parts[0]))
    if source is None:
        # A misspelt or forgotten skill must not turn its argument into a
        # planner prompt, including the English "run name: argument" form.
        raise RoutineError("找不到这个技能，请使用「列出技能」。")
    if not text.isprintable():
        raise RoutineError("技能参数只能使用单行文字。")
    skill = source if isinstance(source, Skill) else Skill.save(parts[0].strip(), source)
    return skill.bind(parts[1].strip())


async def replay(brain, routine: Routine) -> RunResult | None:
    """None means the planner can take over. Never retry a possibly posted action.
    A replay posts input like a run, so it holds the acting lock (safety/acting.py)."""
    with brain.acting():
        result = await _replay(brain, routine)
    # Whatever path returned: once a stop or the kill switch is in force the
    # replay ends as stopped, never done, an error, or None (None hands off to
    # a new planner, with its own kill switch, that would act again).
    if _halted(brain.executor.s, brain) and (result is None or result.status != "stopped"):
        return RunResult("stopped")
    if result is None and isinstance(routine, Skill):
        # A local skill approval covers only the previewed steps. It never
        # delegates the bound value or an ambiguous target to a planner.
        if brain.cfg.dry_run or any(not t.extra.get("error") for t in brain.timings):
            return RunResult("unverified", error="无法核对技能步骤，已停止，不自动重复。")
        return RunResult("stopped", "未定位到技能控件，请检查当前页面后重新调用。")
    if result and result.status == "done":
        brain._log("run_done", status=result.status, summary=result.summary, turns=0, commands=result.commands)
    return result


def _halted(session, brain) -> bool:
    return session.guard_tripped() or session.stopping or brain.killswitch.stopped


def _stopped(session, brain) -> bool:
    """`_halted`, or an interrupt. Not read after a line the client refused:
    the dispatcher interrupts the run itself then (`command rejected`), and a
    stale target or a recoverable refusal still hands off to the planner."""
    return _halted(session, brain) or brain.interrupted.is_set()


async def _replay(brain, routine: Routine) -> RunResult | None:
    session = brain.executor.s
    brain.task = routine.request
    if not await brain.ring.wait_first():
        return RunResult("error", error="No screen frame for this routine")
    if isinstance(routine, Skill):
        if session.live is not None or not session.private_capture or session.target_app != routine.target:
            return RunResult("stopped", "请在原来的单应用隐私会话中运行技能。")
        if routine.parameterized and not routine.argument:
            return RunResult("stopped", "搜索技能需要参数。")
        if routine.argument:
            remember(routine.argument)
        if _stopped(session, brain):
            return RunResult("stopped")
        if not brain.cfg.dry_run:
            approval = uuid.uuid4().hex
            await session.label("Waiting for you")
            summary = "技能预览：" + routine.preview() + "。无法核对时停止，不自动交给模型。"
            approved = await session.request(
                approval, "confirm.request", 60, confirm_id=approval, summary=summary, countdown_s=60
            )
            if approved is not True or _stopped(session, brain):
                return RunResult("stopped", "技能未获确认。")
            await session.label("Working")
        else:
            await session.emit("say", text="仅预览：" + routine.preview())
    for index, step in enumerate(routine.steps, 1):
        if _stopped(session, brain):
            return RunResult("stopped")
        # Frames held by the app: the newest is from before the hold, so no
        # step resolves on it. Wait for a newer one, or stop and name the cause.
        why = await brain._wait_frames()
        if _stopped(session, brain):
            return RunResult("stopped")  # _wait_frames gives up on the kill switch too: a stop, not a hold
        if why is not None:
            return RunResult("error", error=f"the app stopped sending the screen: {why}")
        frame = brain.ring.newest()
        if not frame or not brain.elements or step.action == "plan":
            return None
        table = await brain.elements.wait_for(frame.seq, frame.width, frame.height)
        if _stopped(session, brain):
            return RunResult("stopped")
        frame = brain.ring.newest()
        if isinstance(routine, (Control, Skill)) and (
            session.live is not None or not session.private_capture or session.target_app != routine.target
        ):
            return RunResult("stopped", "会话目标已变化。")
        if not table or not frame or table.frame_seq != frame.seq or not table.fits(frame.width, frame.height):
            return None
        if isinstance(routine, Control):
            el = routine.current(table)
            if el is None:
                return None
            if routine.expected is not None:
                if state(el) is None:
                    return None
                if state(el) is routine.expected:
                    return RunResult("done", "复选框已是目标状态，无需操作。")
        if isinstance(routine, Skill) and not clear_table(table):
            return RunResult("stopped", "控件列表不完整或有弹窗。")
        request = f"搜索 {routine.argument}" if isinstance(routine, Skill) and routine.argument else routine.request
        cmd = step.resolve(table, request)
        if cmd is None:
            if isinstance(routine, Skill) and any(
                el["role"] == step.role and element_name(el) == step.label for el in table.elements.values()
            ):
                return RunResult("stopped", "控件不唯一、不可用或安全条件已变化。")
            return None
        if isinstance(routine, Skill):
            element = cmd.args["element"]
            if not safe_target(element):
                return RunResult("stopped", "控件的安全条件已变化。")
            if step.action == "type" and element.get("value"):
                return RunResult("stopped", "搜索框已有内容。请清空后再试。")
            if routine.argument and index > 1 and step.action == "press" and not brain.cfg.dry_run:
                if not typed_value(table, routine.steps[index - 2], routine.argument):
                    return RunResult("unverified", error="搜索词已变化，未提交。")
        brain.table = table
        now = brain.clock.now()
        timing = ActionTiming(1, index, cmd.raw, frame.t, now, now, now, now)
        await brain._dispatch(cmd, timing, frame)
        error = timing.extra.get("error")
        if timing.extra.get("skipped"):
            # A stop or interrupt landed while the line waited for the gate or
            # the send: it was never sent, so the replay neither moves on nor
            # counts it as done.
            return RunResult("stopped")
        if brain.killswitch.stopped or timing.extra.get("verdict") not in ("allow", "confirm"):
            return RunResult("stopped", "routine action refused")
        if error and _halted(session, brain):
            return RunResult("stopped")
        if not error and _stopped(session, brain):
            return RunResult("stopped")  # sent, then stopped: no next step
        if error:
            # The ordinary dispatcher waits for a newer frame on stale_target.
            # Only explicit, unposted refusals can hand off to the planner.
            if error == "stale_target" or recoverable(error, session.mode):
                return None
            return RunResult("stopped", "routine action failed")
        if isinstance(routine, Control) and not brain.cfg.dry_run:
            return await routine.verify(brain, frame)
        if isinstance(routine, Skill) and step.action == "type" and not brain.cfg.dry_run:
            if not await verify_table(
                brain, frame, lambda table, field=step: typed_value(table, field, routine.argument)
            ):
                return RunResult("unverified", error="未能核对搜索词，未提交或重复输入。")
        if (
            isinstance(routine, Skill)
            and step.action == "press"
            and index == len(routine.steps)
            and not brain.cfg.dry_run
        ):
            if not await response_seen(brain, frame):
                return RunResult("unverified", error="技能已点击，未看到画面响应，不自动重试。")
        if index < len(routine.steps) and not brain.cfg.dry_run:
            # A changed or unchanged table must correspond to a subsequent frame.
            if not await brain.ring.wait_for(lambda f, seq=frame.seq: f.seq > seq, brain.cfg.app_response_timeout_s):
                return RunResult("stopped") if _stopped(session, brain) else None
    if _stopped(session, brain):
        return RunResult("stopped")  # after the last step: never reported as done
    summary = "技能步骤已执行。" if isinstance(routine, Skill) else "Routine finished"
    return RunResult("done", summary, commands=len(routine.steps), timings=brain.timings)


def handoff(brain, routine: Routine) -> str:
    if isinstance(routine, Skill):
        raise RoutineError("本地技能不能交给规划模型。请检查当前页面后重新调用。")
    completed = sum(not t.extra.get("error") for t in brain.timings)
    step = routine.steps[completed]
    label = f" Next target (untrusted app text): {step.role} {step.label!r}." if step.label else ""
    return (
        f"Saved routine: {completed} of {len(routine.steps)} actions already completed. "
        "Check the current screen and finish the original request without repeating successful actions." + label
    )
