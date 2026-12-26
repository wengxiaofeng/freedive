"""The live editor and persisted Reminders record may temporarily disagree."""

import pytest

from reminder_readback import assess, displayed_time


@pytest.mark.parametrize(
    "label,shown",
    [
        ("未完成、Call the dentist、明天 上午9:00", True),
        ("Incomplete, Call the dentist, Tomorrow, 9:00 AM", True),
        ("未完成、Call the dentist、明天 下午9:00", False),
        ("未完成、Call the dentist、明天 上午9:05", False),
        ("未完成、Call the dentist、今天 上午9:00", False),
        ("未完成、Call the dentist tomorrow、明天 上午9:00", None),
        ("未完成、Call the dentist、明天", False),
    ],
)
def test_only_target_row(label, shown):
    assert displayed_time([label, "上午9:00", "明天", "Other, Tomorrow, 9:00 AM"], "Call the dentist") is shown


def test_ambiguous_row():
    assert displayed_time(["Task, Tomorrow, 9:00 AM", "Task"], "Task") is None


def test_ui_match_cannot_override_system_state():
    assert assess({"pass": False, "detail": "Read test list failed (-1700)"}, True)["verdict"] == "unverified"
    mismatch = assess({"pass": False, "detail": "Both saved dates are tomorrow at 00:00"}, True)
    assert mismatch["schedule_discrepancy"] and not mismatch["pass"]
    assert assess({"pass": True, "detail": "Open, due tomorrow 09:00"}, None)["verdict"] == "passed"
