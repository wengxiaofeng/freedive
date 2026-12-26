"""Read a visible Shortcuts action card using injected, read-only AX access.

The caller verifies the test shortcut's UUID, editor window and title. This
check only establishes the displayed action and its literal argument.
"""

import math
import re

_EN = r"Show(?:\s+(?:Result|Content|Alert|Notification))?"
_ZH = r"显示(?:结果|内容|提醒|警告|通知)?"
_SHOW = re.compile(rf"{_EN}|{_ZH}", re.IGNORECASE)
_SKIP = {
    "AXToolbar",
    "AXMenuBar",
    "AXMenu",
    "AXSheet",
    "AXPopover",
    "AXDrawer",
    "AXBrowser",
    "AXOutline",
    "AXSearchField",
    "AXSecureTextField",
    "AXTabGroup",
    "AXSidebar",
    "AXDialog",
    "AXTitleBar",
}
_FIELDS = {"AXTextField", "AXTextArea"}
_LABELS = {"AXStaticText", "AXButton", "AXPopUpButton", "AXGroup"}
_NON_CONTENT = re.compile(r"sidebar|search|inspector|suggestions|actionlibrary|搜索|侧边栏|边栏", re.I)


def _box(raw):
    if raw and len(raw) == 4 and all(math.isfinite(v) for v in raw) and min(raw[2:]) > 0:
        return raw
    return None


def _paired(label, argument):
    """An inline parameter follows its verb on the same line."""
    x, y, w, h = label
    x2, y2, w2, h2 = argument
    overlap = min(y + h, y2 + h2) - max(y, y2)
    return overlap >= min(h, h2) * 0.5 and x2 + w2 / 2 > x + w / 2 and x2 - x - w <= 80


def editor_has_parameter(window, read, rect, expected="Hello"):
    """Match a show action with an exact parameter, never a title or search hit.

    read(node, name) returns an AX attribute or None. rect(node) returns a
    screen-space (x, y, width, height) tuple or None. No text leaves this function.
    """
    bounds = _box(rect(window))
    if not bounds or read(window, "AXRole") != "AXWindow" or not expected.strip():
        return False
    left, top, width, height = bounds
    literal = re.escape(expected)
    quoted = rf'(?:{literal}|"{literal}"|“{literal}”|「{literal}」)'
    combined = re.compile(rf"(?:(?i:{_EN})[\s:：,，]+|{_ZH}[\s:：,，]*){quoted}")
    remaining = 350

    def visit(node, depth, divider):
        nonlocal remaining
        remaining -= 1
        role = read(node, "AXRole")
        if not role or role in _SKIP or (depth and role == "AXWindow") or read(node, "AXHidden"):
            return False, None, None
        if read(node, "AXSubrole") in _SKIP:
            return False, None, None
        description = read(node, "AXDescription")
        if any(_NON_CONTENT.search(str(value or "")) for value in (read(node, "AXIdentifier"), description)):
            return False, None, None
        # With no accessible splitter, use the left portion of the editor as
        # a conservative fallback. A measured splitter takes precedence.
        right = divider if divider is not None else left + width * 0.72
        box = _box(rect(node))
        if box and (box[0] >= right or box[1] >= top + height):
            return False, None, None
        label = argument = None
        if box and left <= box[0] + box[2] / 2 < right and top + 40 < box[1] + box[3] / 2 < top + height:
            if role in _LABELS:
                for text in (read(node, "AXTitle"), description, read(node, "AXValue")):
                    if not isinstance(text, str):
                        continue
                    if combined.fullmatch(text):
                        return True, None, None
                    if _SHOW.fullmatch(text):
                        label = box
                    elif text == expected and role != "AXGroup" and read(node, "AXPlaceholderValue") != expected:
                        argument = box
            elif (
                role in _FIELDS
                and not read(node, "AXFocused")
                and read(node, "AXValue") == expected
                and read(node, "AXPlaceholderValue") != expected
            ):
                argument = box
        if remaining <= 0 or depth >= 16 or role in _FIELDS or role == "AXStaticText":
            return False, label, argument

        children = read(node, "AXChildren") or ()
        if role == "AXSplitGroup":
            # Shortcuts puts its action catalogue to the right of the canvas.
            for child in children:
                if read(child, "AXRole") == "AXSplitter" and (bar := _box(rect(child))) and bar[3] > bar[2]:
                    divider = min(divider if divider is not None else left + width, bar[0])
        labels = [label] if label else []
        args = [argument] if argument else []
        for child in children:
            if remaining <= 0:
                break
            passed, verb, value = visit(child, depth + 1, divider)
            if passed:
                return True, None, None
            if verb:
                labels.append(verb)
            if value:
                args.append(value)
        if role not in {"AXWindow", "AXSplitGroup", "AXTable", "AXList"} and any(
            _paired(a, b) for a in labels for b in args
        ):
            return True, None, None
        # Keep partial matches local to their card. Never collect labels from
        # one row and the text of a different row or neighbouring panel.
        return False, label if role != "AXGroup" else None, argument

    return visit(window, 0, None)[0]
