"""Show an authorized Save sheet from an app-only frame. Keep writes separately gated."""


def matches_directory(url, expected):
    """AXURL may be a relative NSURL with a base URL. Its description is not its path."""
    if isinstance(url, str):
        return url.rstrip("/") in (str(expected), expected.as_uri())
    if not callable(getattr(url, "isFileURL", None)) or not url.isFileURL():
        return False
    return url.host() in (None, "", "localhost") and url.path() == str(expected)


def verified_destination(expected, *, location, popup_url, selected_urls):
    """Match the current location, never just a visible name or highlighted row."""
    if location != expected.name:
        return False
    if popup_url is not None:
        return matches_directory(popup_url, expected)
    return any(matches_directory(url, expected) for url in selected_urls)


def show_save_sheet(mask, frame, rect, *, owner, attached, windows):
    """Copy only the focused sheet attached to the test document, in frame coordinates.

    The caller provides window IDs and rectangles from the bound test PID only.
    Refuse other windows, stale geometry and partially captured sheets.
    """
    if not attached or owner not in windows or len(windows) != 2 or not rect or mask.size != frame.size:
        return False
    x1, y1, x2, y2 = rect
    if not (0 <= x1 < x2 <= frame.width and 0 <= y1 < y2 <= frame.height):
        return False
    other = next(box for wid, box in windows.items() if wid != owner)
    if not other or any(abs(a - b) > 2 for a, b in zip(other, rect, strict=True)):
        return False
    mask.paste(frame.crop(rect), rect)
    return True
