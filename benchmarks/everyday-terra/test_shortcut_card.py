"""Synthetic Shortcuts editor trees. No macOS or application access."""

import pytest

from shortcut_card import editor_has_parameter


def node(role, *children, box=(100, 200, 1000, 700), **attrs):
    return dict(AXRole=role, AXChildren=children, box=box, **attrs)


def card(*children, **attrs):
    return node("AXGroup", *children, box=(115, 260, 510, 96), **attrs)


def label(text="显示"):
    return node("AXStaticText", box=(294, 284, 27, 22), AXDescription=text)


def field(role="AXButton", **attrs):
    return node(role, box=(321, 284, 90, 22), **attrs)


def editor(*children, **attrs):
    return node("AXWindow", node("AXSplitGroup", node("AXScrollArea", *children)), **attrs)


def check(root, expected="Hello"):
    return editor_has_parameter(root, dict.get, lambda n: n["box"], expected)


@pytest.mark.parametrize("prefix", ["显示", "显示提醒", "Show", "Show Result", "Show Notification"])
def test_split_description_and_parameter_inside_editor_table(prefix):
    row = node("AXRow", card(label(prefix), field(AXDescription="Hello")))
    assert check(editor(node("AXTable", row)))


@pytest.mark.parametrize("value", ["显示 Hello", "显示Hello", 'Show Result: "Hello"', "显示内容：“Hello”"])
def test_combined_run(value):
    assert check(editor(card(label(value))))


def test_flattened_action_pairs_adjacent_siblings():
    assert check(editor(label(), field(AXTitle="Hello")))
    assert not check(editor(label(), node("AXButton", box=(321, 344, 90, 22), AXTitle="Hello")))


def test_different_literal_is_case_sensitive_and_escaped():
    assert check(editor(card(label("Show [A+B]"))), "[A+B]")
    assert not check(editor(card(label("Show A"))), "[A+B]")


@pytest.mark.parametrize("text", ["Say Hello", "Show hello", "Show Hello there", "Show", "Hello", "Display Hello"])
def test_title_or_substring_is_not_a_card(text):
    assert not check(editor(card(label(text)), AXTitle="Show Hello"))


@pytest.mark.parametrize("role", ["AXToolbar", "AXOutline", "AXSidebar", "AXPopover", "AXSheet", "AXSearchField"])
def test_no_evidence_from_title_bar_sidebar_or_search(role):
    assert not check(editor(node(role, card(label("Show Hello")))))


def test_search_suggestions_and_catalogue_not_counted_even_when_matching():
    assert not check(editor(node("AXGroup", label("Show Hello"), AXIdentifier="search-results")))
    assert not check(editor(node("AXGroup", label("Show Hello"), AXDescription="搜索")))
    assert not check(editor(node("AXStaticText", box=(888, 280, 120, 20), AXValue="Show Hello")))
    split = node("AXSplitter", box=(540, 260, 1, 620))
    hit = node("AXStaticText", box=(560, 280, 90, 20), AXTitle="Show Hello")
    assert not check(node("AXWindow", node("AXSplitGroup", split, hit)))


def test_measured_splitter_takes_precedence_over_fallback():
    split = node("AXSplitter", box=(1000, 260, 1, 620))
    hit = node("AXStaticText", box=(855, 280, 110, 20), AXTitle="Show Hello")
    assert check(node("AXWindow", node("AXSplitGroup", hit, split)))


def test_does_not_join_sibling_cards():
    assert not check(editor(card(label()), card(field(AXTitle="Hello"))))
    assert not check(editor(card(label()), card(field("AXTextField", AXValue="Hello"))))


@pytest.mark.parametrize(
    "control",
    [
        field("AXTextField", AXValue="Hello", AXSubrole="AXSearchField"),
        field("AXTextArea", AXValue="Hello", AXFocused=True),
        field("AXTextField", AXDescription="Hello"),
        field("AXTextField", AXValue="Hello", AXPlaceholderValue="Hello"),
        field("AXTextField", AXValue="Show Hello"),
        field(AXDescription="输入"),
        field(AXPlaceholderValue="Hello", AXDescription="Hello"),
        field(AXValue="Hello", AXHidden=True),
    ],
)
def test_placeholder_wrong_control_or_pending_edit_does_not_pass(control):
    assert not check(editor(card(label(), control)))


def test_unfocused_text_value_after_commit():
    assert check(editor(card(label(), field("AXTextArea", AXValue="Hello", AXFocused=False))))


def test_geometry_or_window_missing():
    assert not check(node("AXGroup", card(label("Show Hello"))))
    assert not check(node("AXWindow", card(label("Show Hello")), box=None))
    assert not check(editor(card(node("AXStaticText", AXTitle="Show Hello", box=None))))
