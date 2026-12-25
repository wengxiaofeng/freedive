import AppKit
import ApplicationServices
import FreefallCore

/// Direct AXSelectedText writes can leave a newly converted TextEdit document
/// waiting on NSDocument's serialization semaphore at the next Save. Use
/// normal Unicode input in the document body. Save panels still use AX.
enum TextEditInput {
    /// AppKit can interpret a Unicode event starting with a newline as a
    /// single editing command and silently discard the rest of the chunk.
    /// Split those boundaries without introducing any shortcut keystrokes.
    static func plan(_ text: String) throws -> [OSEvent] {
        var result = [OSEvent]()
        var held = HeldState()
        var pending = ""
        func flush() throws {
            guard !pending.isEmpty else { return }
            let chunks = try EventPlanner.plan(.type(text: pending), mapping: nil, held: &held)
            for chunk in chunks {
                if let part = chunk.text, part.hasPrefix(" "), part.count > 1 {
                    result.append(OSEvent(.unicode, text: " "))
                    result.append(OSEvent(.unicode, text: String(part.dropFirst())))
                } else {
                    result.append(chunk)
                }
            }
            pending = ""
        }
        for ch in text {
            if ch.isNewline || ch == "\t" {
                try flush()
                result.append(OSEvent(.unicode, text: ch == "\r\n" || ch == "\r" ? "\n" : String(ch)))
            } else {
                pending.append(ch)
            }
        }
        try flush()
        return result
    }

    enum Target {
        case ordinary
        case unavailable
        case document(ProcessIdentity, current: () -> Bool, matches: (_ inserted: String) -> Bool)
    }

    static func target(pid: pid_t, requested: AXNode?) -> Target {
        guard NSRunningApplication(processIdentifier: pid)?.bundleIdentifier == "com.apple.TextEdit" else {
            return .ordinary
        }
        let app = AXNode.application(pid: pid)
        guard let focus = app.focused, focus.pid == pid, focus.isText,
              requested.map({ CFEqual($0.element, focus.element) }) ?? true else { return .unavailable }
        guard focus.role == "AXTextArea" else { return .ordinary }
        guard let process = ProcessIdentity.of(pid), let window = app.node(kAXFocusedWindowAttribute),
              window.pid == pid, window.subrole == "AXStandardWindow",
              let owner = focus.node(kAXWindowAttribute), CFEqual(owner.element, window.element),
              let start = Executor.AXTextField(focus).readRange(), start.location != NSNotFound else {
            return .unavailable
        }
        return .document(process, current: {
            guard let current = app.node(kAXFocusedWindowAttribute), CFEqual(current.element, window.element),
                  let field = app.focused, field.pid == pid, CFEqual(field.element, focus.element),
                  field.enabled, !field.isSecure else { return false }
            return true
        }, matches: { inserted in
            // Read only the inserted span. The entire document may be large,
            // and no pre-existing text belongs in this command's receipt.
            let expected = Executor.normalizeAXText(inserted)
            guard let caret = Executor.AXTextField(focus).readRange(),
                  caret == NSRange(location: start.location + expected.utf16.count, length: 0) else { return false }
            var range = CFRange(location: start.location, length: expected.utf16.count)
            var result: CFTypeRef?
            guard let parameter = AXValueCreate(.cfRange, &range),
                  AXUIElementCopyParameterizedAttributeValue(focus.element, kAXStringForRangeParameterizedAttribute as CFString,
                                                            parameter, &result) == .success,
                  let actual = result as? String else { return false }
            return Executor.normalizeAXText(actual) == expected
        })
    }
}
