"""Local selection of mid-turn screen updates, after capture's privacy checks."""

from __future__ import annotations

from io import BytesIO
from typing import Callable

from PIL import Image, ImageChops

from ..types import Frame
from .gate import THUMB, thumbnail


def mapping_changed(before: Frame, after: Frame) -> bool:
    """A move between displays or capture regions invalidates the old pixel mapping."""
    return (before.width, before.height, before.display) != (after.width, after.height, after.display) or any(
        before.meta.get(k) != after.meta.get(k) for k in ("display", "scale", "region")
    )


def layout_changed(before: Frame, after: Frame) -> bool:
    """A new mapping or window can matter even when most pixels are identical."""
    return mapping_changed(before, after) or before.meta.get("windows") != after.meta.get("windows")


def change_thumbnail(frame: Frame) -> Image.Image:
    with Image.open(BytesIO(frame.jpeg), formats=["JPEG"]) as image:
        image.draft("RGB", THUMB)
        return thumbnail(image, color=True)


def significant_change(
    before: Frame,
    after: Frame,
    min_area: float,
    *,
    on_invalid: bool = False,
    preview: Callable[[Frame], Image.Image] = change_thumbnail,
) -> bool:
    """Compare with the frame the model saw, not just the preceding sample.

    Counting the actual changed pixels rejects two distant blinking carets
    even if their bounding rectangle spans the screen. Dense local changes
    (a small popup) can qualify without covering the full area threshold.
    """
    if layout_changed(before, after):
        return True
    if before.jpeg == after.jpeg:
        return False
    try:
        diff = ImageChops.difference(preview(before), preview(after))
    except (OSError, ValueError, Image.DecompressionBombError):
        return on_invalid  # never forward undecodable updates, or rely on them for verification
    # A status indicator can change from red to green at the same luminance.
    red, green, blue = diff.split()
    strongest = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    mask = strongest.point([0] * 18 + [255] * (256 - 18))
    if mask.histogram()[255] >= min_area * mask.width * mask.height:
        return True
    return mask.resize((8, 5), Image.Resampling.BOX).getextrema()[1] >= 128


def evidence_changed(before: Frame, after: Frame, min_area: float, *, on_invalid: bool = False) -> bool:
    """Verification and watches also care about a single badge on a large desktop."""
    from .gate import dense_change, detail_grid

    if significant_change(before, after, min_area, on_invalid=on_invalid):
        return True
    if before.jpeg == after.jpeg:
        return False

    def grid(frame: Frame) -> Image.Image:
        with Image.open(BytesIO(frame.jpeg), formats=["JPEG"]) as im:
            if im.size != (frame.width, frame.height) or im.width * im.height > 16_000_000:
                raise ValueError("invalid frame size")
            im.draft("RGB", (max(1, frame.width // 4), max(1, frame.height // 4)))
            return im.convert("RGB") if min(frame.width, frame.height) >= 4 else detail_grid(im)

    try:
        return dense_change(grid(before), grid(after))
    except (OSError, ValueError, Image.DecompressionBombError):
        return on_invalid
