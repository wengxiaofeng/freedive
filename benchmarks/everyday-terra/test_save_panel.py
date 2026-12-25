from pathlib import Path

import pytest
from PIL import Image

from save_panel import matches_directory, show_save_sheet, verified_destination

DESTINATION = Path("/test/Desktop/example")
SHEET = (14, 12, 80, 60)
DOCUMENT = (20, 6, 70, 80)


def test_only_attached_sheet_visible():
    source = Image.new("RGB", (100, 90), "white")
    output = Image.new("RGB", source.size, "black")
    assert show_save_sheet(output, source, SHEET, owner=1, attached=True, windows={1: DOCUMENT, 2: SHEET})
    assert output.getbbox() == SHEET
    assert output.crop(SHEET).tobytes() == source.crop(SHEET).tobytes()


@pytest.mark.parametrize(
    ("attached", "windows"),
    [
        (False, {1: DOCUMENT, 2: SHEET}),
        (True, {1: DOCUMENT}),
        (True, {3: DOCUMENT, 2: SHEET}),
        (True, {1: DOCUMENT, 2: SHEET, 3: DOCUMENT}),
        (True, {1: DOCUMENT, 2: (10, 12, 80, 60)}),
    ],
)
def test_wrong_window_is_not_exposed(attached, windows):
    source = Image.new("RGB", (100, 90), "white")
    output = Image.new("RGB", source.size, "black")
    assert not show_save_sheet(output, source, SHEET, owner=1, attached=attached, windows=windows)
    assert output.getbbox() is None


def test_relative_file_url_uses_resolved_path():
    foundation = pytest.importorskip("Foundation")
    base = foundation.NSURL.fileURLWithPath_isDirectory_(str(DESTINATION.parent), True)
    url = foundation.NSURL.URLWithString_relativeToURL_("example/", base)
    assert matches_directory(url, DESTINATION)
    assert not matches_directory(url, Path("/another/example"))
    assert not matches_directory(
        foundation.NSURL.URLWithString_("https://example.org/test/Desktop/example"), DESTINATION
    )


def test_selected_path_and_location_must_agree():
    def confirmed(label, selected, popup=None):
        return verified_destination(DESTINATION, location=label, popup_url=popup, selected_urls=selected)

    target = DESTINATION.as_uri()
    other = "file:///other/example"
    assert not confirmed("桌面", [target])
    assert not confirmed("example", [])
    assert not confirmed("example", [other])
    assert not confirmed("example", [target], other)
    assert confirmed("example", [target])
    assert confirmed("example", [], target)
