"""Read-only Shortcuts benchmark verification. Never run a shortcut to grade it.

The fixture must first identify the newly created shortcut by its UUID and
exact name. Only inspect descendants of its single, pinned editor window.
"""

import re

from shortcut_card import editor_has_parameter


def result(verdict, detail):
    # The original poller stops only on a confirmed pass. Keep that protocol,
    # and use verdict to distinguish a missing observation from a failed task.
    return {"pass": verdict == "passed", "verdict": verdict, "detail": detail}


def _unknown():
    return result("unverified", "Cannot verify the action and its text in the target editor")


def check_window(windows, read, rect, bounds, title, expected):
    """Match only the named editor at the window server's verified bounds."""
    name = re.compile(rf"{re.escape(title)}(?:\s*[-–—]\s*(?:Shortcuts|快捷指令))?")

    def matches(w):
        if read(w, "AXRole") != "AXWindow" or read(w, "AXMinimized") or read(w, "AXSheets"):
            return False
        box = rect(w)
        if not box or len(box) != 4 or not all(abs(a - b) <= 3 for a, b in zip(box, bounds, strict=True)):
            return False
        return bool(name.fullmatch(read(w, "AXTitle") or ""))

    if not bounds or len(bounds) != 4 or not title or not expected:
        return _unknown()
    matches_now = [w for w in windows if matches(w)]
    if len(matches_now) != 1:
        return _unknown()
    window = matches_now[0]
    if editor_has_parameter(window, read, rect, expected) and matches(window):
        return result("passed", "AX: verified editor title, show action and exact argument")
    return _unknown()


def check_editor(pid, window_id, title, expected):
    """Read an existing test editor even when a different window has focus."""
    if not pid or not window_id or pid <= 0 or window_id <= 0:
        return _unknown()
    import AppKit
    import ApplicationServices as ax
    import Quartz

    if not ax.AXIsProcessTrusted():
        return _unknown()
    app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if not app or app.bundleIdentifier() != "com.apple.shortcuts" or app.isTerminated():
        return _unknown()

    def bounds():
        rows = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionIncludingWindow, window_id)
        if not rows or len(rows) != 1:
            return None
        row = rows[0]
        if row.get("kCGWindowOwnerPID") != pid or row.get("kCGWindowNumber") != window_id:
            return None
        if row.get("kCGWindowLayer") != 0 or not row.get("kCGWindowIsOnscreen"):
            return None
        b = row["kCGWindowBounds"]
        return tuple(b[k] for k in ("X", "Y", "Width", "Height"))

    def read(e, key):
        err, value = ax.AXUIElementCopyAttributeValue(e, key, None)
        return None if err else value

    def rect(e):
        pos, size = read(e, "AXPosition"), read(e, "AXSize")
        if pos is None or size is None:
            return None
        ok1, p = ax.AXValueGetValue(pos, ax.kAXValueCGPointType, None)
        ok2, s = ax.AXValueGetValue(size, ax.kAXValueCGSizeType, None)
        return (p.x, p.y, s.width, s.height) if ok1 and ok2 else None

    original = bounds()
    if not original:
        return _unknown()
    root = ax.AXUIElementCreateApplication(pid)
    outcome = check_window(read(root, "AXWindows") or (), read, rect, original, title, expected)
    return outcome if not app.isTerminated() and bounds() == original else _unknown()
