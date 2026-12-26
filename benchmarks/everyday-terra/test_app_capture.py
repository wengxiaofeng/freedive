from types import SimpleNamespace

import pytest

from app_capture import AppCapture


def fixture():
    props = {
        "app": {"AXMainWindow": "main", "AXFocusedWindow": "popup", "AXWindows": ["main", "popup"]},
        "main": {"AXRole": "AXWindow", "AXChildren": ["split", "popup"]},
        "split": {"AXRole": "AXSplitGroup", "AXChildren": ["sidebar", "heading"]},
        "sidebar": {"AXRole": "AXOutline", "AXChildren": ["entry"]},
        "entry": {"AXRole": "AXRow", "AXTitle": "test-42", "AXWindow": "main"},
        "heading": {"AXRole": "AXTextArea", "AXDescription": "test-42", "AXWindow": "main"},
        "popup": {"AXRole": "AXPopover", "AXTitle": "test-42", "AXWindow": "main"},
    }
    app = SimpleNamespace(isTerminated=lambda: False)
    return AppCapture(app, "app", "test-42", read=lambda node, name: props[node].get(name)), props


def test_popover_and_sidebar_do_not_hide_application_or_block_matching_header():
    capture, _ = fixture()
    assert capture.active()
    for message in (
        b"unmodified image",
        '{"type":"media.frame.meta","data":{"windows":2}}',
        '{"type":"ax.elements","data":{"elements":[{"role":"AXSheet"}]}}',
        '{"type":"client.state","data":{"held":[]}}',
    ):
        assert capture.observe(message) is message
    assert capture.counts == {"frames": 1, "multi_window_frames": 1, "ax_tables": 1}


@pytest.mark.parametrize("change", ["header", "main", "owner", "process"])
def test_visibility_alone_never_authorizes_a_write(change):
    capture, props = fixture()
    assert capture.active()
    if change == "header":
        # The sidebar and the popover still contain the marker.
        props["heading"]["AXDescription"] = "other"
    elif change == "main":
        props["app"]["AXMainWindow"] = "other"
    elif change == "owner":
        props["heading"]["AXWindow"] = "other"
    else:
        capture.instance.isTerminated = lambda: True
    assert not capture.active()


def test_header_can_be_recreated_in_the_same_window():
    capture, props = fixture()
    assert capture.active()
    props["new"] = props["heading"].copy()
    props["heading"].clear()
    props["split"]["AXChildren"] = ["new"]
    assert capture.active()
