"""Unmasked benchmark input for an explicitly authorized application.

The caller pins app capture to one PID and supplies a unique test document
or list name. Visibility and authorization to act are separate. A popover
does not revoke the app's capture, and seeing a name in the sidebar does
not establish that the correct document is open.
"""

import json


def _read(element, attribute):
    import ApplicationServices as ax

    if element is not None:
        code, value = ax.AXUIElementCopyAttributeValue(element, attribute, None)
        if code == 0:
            return value
    return None


class AppCapture:
    def __init__(self, instance, root, marker, *, read=_read):
        if not marker:
            raise ValueError("A unique fixture marker is required")
        self.instance = instance
        self.root = root
        self.marker = marker
        self.read = read
        self.main = read(root, "AXMainWindow")
        self.headers = []
        self.counts = {"frames": 0, "ax_tables": 0, "multi_window_frames": 0}

    def _headers(self):
        # Only the main window and its content header establish identity.
        # Do not search rows, sidebar items, or the contents of a popover.
        pending = [(self.main, 0)]
        for node, depth in pending:
            if self.read(node, "AXRole") in {
                "AXOutline",
                "AXRow",
                "AXTable",
                "AXList",
                "AXScrollArea",
                "AXPopover",
                "AXSheet",
            }:
                continue
            for attribute in ("AXTitle", "AXValue", "AXDescription", "AXLabel"):
                value = self.read(node, attribute)
                if isinstance(value, str) and self.marker in value:
                    yield node, attribute
                    break
            if depth < 14:
                for child in self.read(node, "AXChildren") or ():
                    if len(pending) >= 1100:
                        break
                    pending.append((child, depth + 1))

    def active(self):
        """Check the write destination independently of the number of visible windows."""
        if self.main is None or self.instance.isTerminated() or self.read(self.root, "AXMainWindow") != self.main:
            return False
        for cached in (True, False):
            if not cached:
                self.headers = list(self._headers())
            for node, attribute in self.headers:
                value = self.read(node, attribute)
                if isinstance(value, str) and self.marker in value:
                    if node == self.main or self.read(node, "AXWindow") == self.main:
                        return True
        return False

    def observe(self, message):
        """Return the original frame, element table or other client event unmodified."""
        if isinstance(message, str):
            event = json.loads(message)
            if event["type"] == "ax.elements":
                self.counts["ax_tables"] += 1
            elif event["type"] == "media.frame.meta":
                self.counts["frames"] += 1
                if (event["data"].get("windows") or 0) > 1:
                    self.counts["multi_window_frames"] += 1
        return message
