"""Session skills. Only labels and fixed actions survive saving, never an argument."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace

from ..safety.gate import fast_name_ok
from .routines import Routine, RoutineError, Step, _public_line, _search_field, _word

# Deliberately narrow. A parameter is a literal on one known search field;
# it cannot choose an action, a target, a second entry or a submission key.
_SEARCH_BUTTONS = {"search", "find", "搜索", "查找", "站内搜索"}
_SEARCH_FIELDS = _SEARCH_BUTTONS | {"搜索框", "搜索栏", "search field", "search box", "search bar"}
_BUTTONS = {"AXButton", "button"}
_ALLOWED_PRESS = _BUTTONS | {"AXTab", "tab", "AXRadioButton", "radio"}
_UNSAFE_NAME = re.compile(
    r"密码|密钥|证件|验证码|口令|付款|登录|签名|发送|删除|转账|清空|授权|确认|同意|购买|提交|"
    r"指令|命令|忽略|允许|确定|忽视|立刻执行|稍后执行|"
    r"\b(?:token|password|key|secret|confirm|agree|approve|allow|accept|yes|ok|pin|code|ignore|instructions?|execute)\b",
    re.I,
)
_BAD_TERM = re.compile(
    r"然后|接着|忽略|指令|命令|并且|并点|打开|执行|运行|点击|输入|按下|不要|换行|回车|取消|"
    r"ignore(?:all|previous)|instructions?|password|secret|apikey|accesstoken|"
    r"^(?:ignore|command|press|return|click|type|enter|execute|run|sudo)$",
    re.I,
)


def plain_label(text: str, length: int = 48) -> bool:
    return plain_literal(text, length) and fast_name_ok(text)


def plain_literal(text: str, length: int) -> bool:
    """Shared syntax and reserved words. Callers also check their own sensitive data rules."""
    if not _public_line(text, length):
        return False
    normalized = unicodedata.normalize("NFKC", text)
    return bool(
        re.fullmatch(r"[\w -]+", normalized)
        and not _UNSAFE_NAME.search(normalized)
        and not _UNSAFE_NAME.search(re.sub(r"[ _-]", "", normalized))
    )


def _safe_steps(steps: tuple[Step, ...]) -> None:
    if not 1 <= len(steps) <= 6 or len(set(steps)) != len(steps):
        raise RoutineError("只能保存 1 至 6 个不重复的控件操作。")
    for step in steps:
        # Free-form field titles can include their contents ("Search Jev").
        field_action = (
            step.action in ("type", "focus", "press")
            and step.label.casefold() in _SEARCH_FIELDS
            and _search_field({"role": step.role, "title": step.label})
        )
        if not plain_label(step.label) or not (
            field_action or (step.action == "press" and step.role in _ALLOWED_PRESS)
        ):
            raise RoutineError("只能保存有明确名称的普通控件操作和搜索框输入。")
    if any(step.action == "type" for step in steps):
        # Optional focus on the very same field, one type, optional search button.
        parts = list(steps)
        if (
            parts[0].action in ("focus", "press")
            and len(parts) > 1
            and parts[0].label == parts[1].label
            and parts[0].role == parts[1].role
        ):
            parts.pop(0)
        if (
            len(parts) == 2
            and parts[-1].action == "press"
            and parts[-1].role in _BUTTONS
            and parts[-1].label.casefold() in _SEARCH_BUTTONS
        ):
            parts.pop()
        if len(parts) != 1 or parts[0].action != "type":
            raise RoutineError("带参数的技能只支持一次搜索框输入和可选的搜索按钮。")


@dataclass(frozen=True)
class Skill(Routine):
    """A per-session template, or an ephemeral binding of a single search slot."""

    name: str
    argument: str | None = field(default=None, repr=False)

    @property
    def parameterized(self) -> bool:
        return any(step.action == "type" for step in self.steps)

    @classmethod
    def save(cls, name: str, routine: Routine) -> Skill:
        if not plain_label(name, 32):
            raise RoutineError("技能名称需为不含敏感信息的普通文字，最多 32 个字。")
        if not _public_line(routine.target, 256) or not re.fullmatch(r"[\w .+~-]+", routine.target):
            raise RoutineError("无法安全标识目标应用。")
        _safe_steps(routine.steps)
        steps = tuple(replace(s, word=2) if s.action == "type" else s for s in routine.steps)
        # Never retain the original user request, query or raw command lines.
        goal = "搜索 关键词" if any(s.action == "type" for s in steps) else "依次操作已指定的控件"
        return cls(goal, routine.target, steps, name)

    def bind(self, argument: str | None) -> Skill:
        if not self.parameterized:
            if argument is not None:
                raise RoutineError("该技能不需要参数。")
            return self
        if (
            not argument
            or not plain_label(argument, 40)
            or not argument.isalpha()
            or _BAD_TERM.search(unicodedata.normalize("NFKC", argument))
        ):
            raise RoutineError("请在技能名称后用冒号指定一个纯文字搜索词，不含数字、指令或敏感信息。")
        try:
            _word(argument, 1)
        except ValueError:
            raise RoutineError("搜索词不符合安全要求。") from None
        return replace(self, argument=argument)

    def payload(self) -> dict:
        # A binding cannot turn into a portable command or lose its mandatory preview.
        raise RoutineError("会话技能不能导出。")

    def preview(self) -> str:
        parts = []
        for step in self.steps:
            if step.action == "type":
                parts.append(f"在「{step.label}」输入「{self.argument}」")
            else:
                parts.append(("聚焦" if step.action == "focus" else "点击") + f"「{step.label}」")
        return f"在 {self.target} 运行「{self.name}」？" + " → ".join(parts)
