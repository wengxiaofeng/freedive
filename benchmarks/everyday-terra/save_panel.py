"""Show an authorized Save sheet from an app-only frame. Keep writes separately gated."""


def matches_directory(url, expected):
    """AXURL may be a relative NSURL with a base URL. Its description is not its path."""
    if isinstance(url, str):
        return url.rstrip("/") in (str(expected), expected.as_uri())
    if not callable(getattr(url, "isFileURL", None)) or not url.isFileURL():
        return False
    return url.host() in (None, "", "localhost") and url.path() == str(expected)


def column_row_bounds(row, column, clip):
    """Include the disclosure gutter of an identified directory row, never a sibling."""
    if not row or not column or not clip:
        return None
    left = max(column[0], clip[0])
    right = min(column[2], clip[2])
    if not (left <= row[0] < row[2] <= right):
        return None
    if not (max(column[1], clip[1]) <= row[1] < row[3] <= min(column[3], clip[3])):
        return None
    return left, row[1], right, row[3]


def sidebar_row_bounds(label, *, sheet, root, display_name, read, bounds):
    """Identify a system shortcut for navigation only, never as proof of the save location."""
    if sheet is None or read(label, "AXRole") != "AXStaticText":
        return None
    if not display_name or (read(label, "AXValue") or read(label, "AXTitle")) != display_name:
        return None
    chain = [label]
    for role in ("AXCell", "AXRow", "AXOutline", "AXScrollArea", "AXSplitGroup", "AXSheet"):
        parent = read(chain[-1], "AXParent")
        if parent is None or read(parent, "AXRole") != role:
            return None
        chain.append(parent)
    _, cell, row, outline, scroll, _, owner = chain
    if owner != sheet:
        return None
    for node in (label, cell, row):
        url = read(node, "AXURL")
        if read(node, "AXEnabled") in (False, 0) or (url is not None and not matches_directory(url, root)):
            return None
    panel, viewport, content = bounds(sheet), bounds(scroll), bounds(outline)
    item, text = bounds(row), bounds(label)
    if not all((panel, viewport, content, item, text)):
        return None
    # The sidebar spans the sheet's left edge. An outline in the file pane
    # starts below the toolbar, even if its AXBrowser covers the entire width.
    if any(abs(panel[i] - viewport[i]) > 2 for i in (0, 1, 3)) or viewport[2] >= (panel[0] + panel[2]) / 2:
        return None
    left = max(panel[0], viewport[0], content[0], item[0])
    right = min(panel[2], viewport[2], content[2], item[2])
    top = max(panel[1], viewport[1], content[1], item[1])
    bottom = min(panel[3], viewport[3], content[3], item[3])
    if left <= text[0] < text[2] <= right and top <= text[1] < text[3] <= bottom:
        return left, top, right, bottom
    return None


def selected_directory_row(node, row, column, *, read):
    """Column view stores its selection on the list, even when the label reports false."""
    if read(node, "AXSelected") or read(row, "AXSelected"):
        return True
    if read(row, "AXRole") != "AXGroup" or read(column, "AXRole") != "AXList":
        return False
    return row in (read(column, "AXSelectedChildren") or ())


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
