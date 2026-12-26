"""Distinguish a selected time in Reminders from the saved schedule."""

import re

# A picker suggestion can say 9:00 even if no time is selected. Match only the
# row containing the expected reminder, in the fixture's verified test list.
_WHEN = re.compile(r"(?:明天|\btomorrow\b).*?(?:上午\s*0?9:00(?!\d)|\b0?9:00\s*AM\b)", re.I)


def displayed_time(rows, title):
    """Return a boolean only for one matching row. Never retain the raw labels."""
    pattern = re.compile(rf"(?:^|[、,]\s*){re.escape(title)}\.?(?=[、,]|$)")
    matches = [bool(_WHEN.search(label)) for label in rows if label and pattern.search(label)]
    return matches[0] if len(matches) == 1 else None


def assess(saved, displayed):
    """UI evidence is diagnostic. Only a positive system readback ends polling early."""
    observed = dict(saved)
    if displayed is not None:
        observed["shown_tomorrow_0900"] = displayed
    if saved["pass"]:
        observed["verdict"] = "passed"
    elif saved["detail"].startswith(("Read test list failed", "Read test list timed out")):
        observed["verdict"] = "unverified"
    else:
        observed["verdict"] = "failed"
        if displayed:
            observed["schedule_discrepancy"] = True
    return observed
