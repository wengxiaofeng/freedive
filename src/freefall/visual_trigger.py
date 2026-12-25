"""Bounded conditions evaluated on the capturing client. No user-supplied code."""

from __future__ import annotations

import json
import re

HINT = """
Local visual trigger available in this shared window. For a requested color transition, especially finding or stopping at a particular colored scene in a video, use watch_until immediately, alone, before playback. This arms a continuous local check, not a timed sleep.
watch_until {"condition":{"type":"color_ratio","color":"#RRGGBB","tolerance":20,"min_ratio":0.5},"start_action":"play","on_match":"pause","timeout_ms":30000}
Choose the requested hex color. min_ratio is the fraction of the region covered (0.01 to 1), tolerance is hue degrees (0 to 60). Optional condition.region is normalized [x,y,width,height] within this image, default whole image. Account for borders and controls. timeout_ms is 500 to 60000. Never guess a playback time. Use play and pause only for a user-requested media task. For observation alone use start_action "none" and on_match "notify". Stop the batch here and check the receipt before reporting the result.
"""


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate property")
        result[key] = value
    return result


def parse_trigger(line: str) -> dict | None:
    """Match the client's schema even when the line came from an untrusted planner."""
    if not line.startswith("watch_until ") or len(line) > 1024 or not line.isascii() or not line.isprintable():
        return None
    try:
        data = json.loads(line[len("watch_until ") :], object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return None
    if type(data) is not dict or data.keys() - {"condition", "start_action", "on_match", "timeout_ms"}:
        return None
    cond = data.get("condition")
    if type(cond) is not dict or cond.keys() - {"type", "region", "color", "tolerance", "min_ratio"}:
        return None
    start, end = data.get("start_action", "none"), data.get("on_match")
    ms, degrees = data.get("timeout_ms"), cond.get("tolerance", 20)
    ratio, box = cond.get("min_ratio"), cond.get("region", [0, 0, 1, 1])
    color = cond.get("color")
    if not (
        start in ("play", "none")
        and (end == "pause" or (end == "notify" and start == "none"))
        and type(ms) is int
        and 500 <= ms <= 60000
        and cond.get("type") == "color_ratio"
        and isinstance(color, str)
        and re.fullmatch(r"#[0-9a-fA-F]{6}", color)
        and type(degrees) is int
        and 0 <= degrees <= 60
        and type(ratio) in (int, float)
        and 0.01 <= ratio <= 1
        and type(box) is list
        and len(box) == 4
        and all(type(value) in (int, float) and 0 <= value <= 1 for value in box)
    ):
        return None
    x, y, w, h = box
    if not (x < 1 and y < 1 and w > 0 and h > 0 and x + w <= 1 and y + h <= 1):
        return None
    return data
