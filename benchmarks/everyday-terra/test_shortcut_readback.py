"""Exercise the same editor check as the signed app benchmark, without a Mac."""

import pytest

from shortcut_readback import check_window
from test_shortcut_card import card, editor, field, label, node


def assess(*windows):
    return check_window(windows, dict.get, lambda n: n["box"], (100, 200, 1000, 700), "Say Hello", "Hello")


def target(*items, **attrs):
    return editor(*items, AXTitle="Say Hello", **attrs)


def test_editor_can_be_unfocused_and_expose_its_argument_as_a_button():
    library = node("AXWindow", AXTitle="All Shortcuts", AXFocused=True)
    actual = target(label(), field(AXTitle="Hello"), AXFocused=False)
    got = assess(library, actual)
    assert got["pass"] and got["verdict"] == "passed"


@pytest.mark.parametrize("text", ["显示内容Hello", "显示结果Hello", "Show Result Hello"])
def test_localized_combined_parameter(text):
    assert assess(target(card(label(text))))["pass"]


@pytest.mark.parametrize(
    "candidate",
    [
        target(card(label(), node("AXButton", AXTitle="Hello", box=(321, 346, 90, 22)))),
        target(card(label(), field(AXTitle="hello"))),
        target(card(label(), field(AXTitle="Hello world"))),
        target(card(label(), field(AXTitle="Hello "))),
        target(card(label(), field(AXTitle="Hello")), AXMinimized=True),
        target(card(label(), field(AXTitle="Hello")), AXSheets=[1]),
        target(card(label("ShowHello"))),
        target(card(label("Hello"))),
        editor(card(label("Show Hello")), AXTitle="Other editor"),
    ],
)
def test_insufficient_editor_evidence_is_not_a_confirmed_failure(candidate):
    got = assess(candidate)
    assert not got["pass"] and got["verdict"] == "unverified"


def test_ambiguous_missing_and_moved_editor():
    win = target(card(label("显示 Hello")))
    assert not assess()["pass"]
    assert not assess(win, win)["pass"]
    win["box"] = (200, 300, 1000, 700)
    assert not assess(win)["pass"]


def test_change_during_readback():
    win = target(card(label("显示 Hello")))

    def read(n, key):
        if key == "AXChildren":
            win["AXTitle"] = "Changed"
        return n.get(key)

    assert not check_window([win], read, lambda n: n["box"], win["box"], "Say Hello", "Hello")["pass"]
