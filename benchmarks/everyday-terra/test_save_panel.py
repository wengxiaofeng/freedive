from pathlib import Path

import pytest
from PIL import Image

from save_panel import (
    column_row_bounds,
    matches_directory,
    selected_directory_row,
    show_save_sheet,
    sidebar_row_bounds,
    verified_destination,
)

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


def test_disclosure_gutter_belongs_to_only_its_row_and_column():
    # Measured in screen points. The client image used a 10/7 scale and (30, 75) origin.
    row = (193, 266, 399.5, 289)
    column = (176, 260, 422, 434)
    clip = (177, 261, 421, 433)
    left, top, right, bottom = column_row_bounds(row, column, clip)
    assert (left, top, right, bottom) == (177, 266, 421, 289)

    def hit(x, y):
        return left <= 30 + x * 0.7 < right and top <= 75 + y * 0.7 < bottom

    assert hit(320, 290)
    assert hit(532, 289)
    assert not hit(560, 289)
    assert not hit(532, 308)
    assert column_row_bounds(row, column, (177, 270, 421, 433)) is None
    assert column_row_bounds(row, (421, 260, 670, 434), clip) is None
    assert column_row_bounds(row, None, clip) is None


@pytest.mark.parametrize("selection, expected", [(["folder"], True), (["other"], False), ([], False), (None, False)])
def test_column_selection_not_derived_from_label(selection, expected):
    tree = {
        "label": {"AXRole": "AXTextField", "AXSelected": False},
        "folder": {"AXRole": "AXGroup"},
        "column": {"AXRole": "AXList", "AXSelectedChildren": selection},
    }

    def selected():
        return selected_directory_row("label", "folder", "column", read=lambda node, key: tree[node].get(key))

    assert selected() is expected
    urls = [DESTINATION.as_uri()] if selected() else []
    assert verified_destination(DESTINATION, location=DESTINATION.name, popup_url=None, selected_urls=urls) is expected
    assert not verified_destination(DESTINATION, location="Desktop", popup_url=None, selected_urls=urls)
    tree["column"]["AXRole"] = "AXGroup"
    assert not selected()
    tree["label"]["AXSelected"] = True
    assert selected()


@pytest.fixture
def sidebar():
    tree = {
        "sheet": {"AXRole": "AXSheet", "box": (38, 151, 918, 599)},
        "split": {"AXRole": "AXSplitGroup", "AXParent": "sheet"},
        "scroll": {"AXRole": "AXScrollArea", "AXParent": "split", "box": (38, 151, 177, 599)},
        "outline": {"AXRole": "AXOutline", "AXParent": "scroll", "box": (37, 150, 178, 780)},
        "row": {"AXRole": "AXRow", "AXParent": "outline", "box": (38, 289, 177, 321)},
        "cell": {"AXRole": "AXCell", "AXParent": "row", "box": (48, 289, 167, 321)},
        "name": {"AXRole": "AXStaticText", "AXParent": "cell", "AXValue": "桌面", "box": (83, 296, 160, 314)},
    }

    def check(sheet="sheet", display_name="桌面"):
        return sidebar_row_bounds(
            "name",
            sheet=sheet,
            root=DESTINATION.parent,
            display_name=display_name,
            read=lambda node, key: tree[node].get(key),
            bounds=lambda node: tree[node].get("box"),
        )

    return tree, check


def test_localized_system_shortcut_only_allows_navigation(sidebar):
    tree, check = sidebar
    assert check() == (38, 289, 177, 321)
    assert check(sheet="other") is None
    assert check(display_name=None) is None
    assert check(display_name="Desktop") is None
    tree["name"]["AXValue"] = "Bureau"
    tree["row"]["box"] = (37, 289, 178, 321)
    assert check(display_name="Bureau") == (38, 289, 177, 321)
    assert not verified_destination(DESTINATION, location="Bureau", popup_url=None, selected_urls=[])


@pytest.mark.parametrize(
    "node, values",
    [
        ("scroll", {"box": (37, 332, 919, 535)}),
        ("scroll", {"box": (38, 235, 177, 599)}),
        ("outline", {"AXRole": "AXBrowser"}),
        ("row", {"box": (37, 691, 178, 719)}),
        ("row", {"AXEnabled": False}),
        ("cell", {"AXURL": "file:///other/Desktop"}),
        ("name", {"AXURL": "file:///other/Desktop"}),
        ("split", {"AXParent": "file-pane"}),
    ],
)
def test_reject_unrelated_or_clipped_sidebar_rows(sidebar, node, values):
    tree, check = sidebar
    tree["file-pane"] = {"AXRole": "AXSplitGroup", "AXParent": "sheet"}
    tree[node].update(values)
    assert check() is None
