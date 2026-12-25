"""Read-only final observation for an isolated, newly opened Safari test page.

Only the web area can leave this module. The caller has already checked the
local file and established the new window ID in safari_window.applescript.
"""

import asyncio
import io
import math


def crop_rect(window, page, size):
    x, y, right, bottom = window
    a, b, c, d = page
    if not all(math.isfinite(v) for v in (*window, *page, *size)) or min(size) <= 0:
        return None
    if not (x <= a < c <= right and y < b < d <= bottom):
        return None
    sx, sy = size[0] / (right - x), size[1] / (bottom - y)
    if abs(sx - sy) > 0.01:
        return None
    left, top = math.ceil((a - x) * sx), math.ceil((b - y) * sy)
    end, base = math.floor((c - x) * sx), math.floor((d - y) * sy)
    if left < end and top < base:
        return left, top, end, base
    return None


def _area(pid, window_id, url):
    import ApplicationServices as ax
    import Quartz

    def attr(node, key):
        if node is not None:
            status, value = ax.AXUIElementCopyAttributeValue(node, key, None)
            if status == 0:
                return value
        return None

    def bounds(node):
        position = attr(node, "AXPosition")
        size = attr(node, "AXSize")
        if not position or not size:
            return None
        p = ax.AXValueGetValue(position, ax.kAXValueCGPointType, None)[1]
        s = ax.AXValueGetValue(size, ax.kAXValueCGSizeType, None)[1]
        return p.x, p.y, p.x + s.width, p.y + s.height

    windows = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionIncludingWindow, window_id)
    if not windows or len(windows) != 1:
        return None
    info = windows[0]
    if info["kCGWindowOwnerPID"] != pid or info["kCGWindowNumber"] != window_id:
        return None
    rect = info["kCGWindowBounds"]
    x, y, w, h = (rect[k] for k in ("X", "Y", "Width", "Height"))
    window = (x, y, x + w, y + h)
    app = ax.AXUIElementCreateApplication(pid)
    if bounds(attr(app, "AXFocusedWindow")) != window:
        return None
    _, node = ax.AXUIElementCopyElementAtPosition(app, x + w / 2, y + h / 2, None)
    for _ in range(16):
        if node is None:
            break
        if attr(node, "AXRole") == "AXWebArea":
            page = bounds(node)
            if page and str(attr(node, "AXURL")) == url:
                return window, page
            break
        node = attr(node, "AXParent")
    return None


async def _call(begin):
    from Foundation import NSDate, NSRunLoop

    result = []
    begin(lambda value, error: result.append(None if error else value))
    async with asyncio.timeout(3):
        while not result:
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.005))
            await asyncio.sleep(0.01)
    return result[0]


async def web_view(pid, window_id, url, *, current):
    """Capture a single test window in memory and recheck its URL and geometry."""
    import AppKit
    import Quartz
    import ScreenCaptureKit as sc
    from PIL import Image

    if not url.startswith("file:///") or not current() or not Quartz.CGPreflightScreenCaptureAccess():
        return None
    content = await _call(
        lambda done: (
            sc.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                True, True, done
            )
        )
    )
    if content is None:
        return None
    target = next((w for w in content.windows() if w.windowID() == window_id), None)
    if target is None or target.owningApplication().processID() != pid:
        return None
    if target.owningApplication().bundleIdentifier() != "com.apple.Safari":
        return None
    scope = sc.SCContentFilter.alloc().initWithDesktopIndependentWindow_(target)
    config = sc.SCStreamConfiguration.alloc().init()
    config.setIgnoreShadowsSingleWindow_(True)
    config.setIncludeChildWindows_(False)
    config.setShowsCursor_(False)
    config.setWidth_(int(target.frame().size.width))
    config.setHeight_(int(target.frame().size.height))
    before = _area(pid, window_id, url)
    if not before or not current():
        return None
    image = await _call(
        lambda done: sc.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(scope, config, done)
    )
    if image is None or _area(pid, window_id, url) != before or not current():
        return None
    rect = crop_rect(*before, (Quartz.CGImageGetWidth(image), Quartz.CGImageGetHeight(image)))
    if not rect:
        return None
    body = Quartz.CGImageCreateWithImageInRect(
        image, Quartz.CGRectMake(rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1])
    )
    if not body:
        return None
    rep = AppKit.NSBitmapImageRep.alloc().initWithCGImage_(body)
    data = rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {})
    with Image.open(io.BytesIO(bytes(data))) as crop:
        return crop.convert("RGB")
