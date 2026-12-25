import AppKit
import ApplicationServices
import FreefallCore

/// Finder list labels and the temporary filename editor are distinct AX nodes.
/// Kept on the serial input queue only, from one verified selection through Return.
final class FinderRename {
    let process: ProcessIdentity
    private let label: AXNode
    private let row: AXNode
    private let outline: AXNode
    private let app: AXNode
    private var window: AXNode?
    private var original = ""
    private var selection: NSRange?
    private var replaceRange: NSRange?
    private var editor: AXNode?
    private var expected: String?
    private var attemptedRestore = false
    private(set) var finished = false

    init?(label: AXNode, pid: pid_t) {
        guard label.role == "AXTextField", let cell = label.parent, cell.role == "AXCell",
              let row = cell.parent, row.role == "AXRow", let outline = row.parent, outline.role == "AXOutline",
              NSRunningApplication(processIdentifier: pid)?.bundleIdentifier == "com.apple.finder",
              let process = ProcessIdentity.of(pid) else { return nil }
        self.process = process
        self.label = label
        self.row = row
        self.outline = outline
        app = AXNode.application(pid: pid)
    }

    // The filename editor briefly owns a different focused window. Check
    // the main window and focus together, and read the row's owner and
    // selection in one request. Never ask an unverified field for its value.
    private func bound(selected: Bool = false, focus: AXNode? = nil, requireFocusedWindow: Bool = false,
                       using reader: AXAttributeReader? = nil) -> Bool {
        let reader = reader ?? AXAttributeReader(pid: process.pid, purpose: .inputValidation)
        var keys = [kAXMainWindowAttribute]
        if focus != nil { keys.append(kAXFocusedUIElementAttribute) }
        else if requireFocusedWindow { keys.append(kAXFocusedWindowAttribute) }
        let rowKeys = selected ? [kAXWindowAttribute, kAXSelectedRowsAttribute] : [kAXWindowAttribute]
        guard ProcessIdentity.stillBound(process, current: ProcessIdentity.of(process.pid)),
              let window, let list = reader.read(outline.element, rowKeys),
              let owner = Self.element(list[0]) ?? label.node(kAXWindowAttribute)?.element,
              CFEqual(owner, window.element),
              let state = reader.read(app.element, keys), Self.element(state[0]) == window.element else { return false }
        if let focus, Self.element(state[1]) != focus.element { return false }
        if requireFocusedWindow, Self.element(state[1]) != window.element { return false }
        if selected {
            guard let rows = list[1] as? [AXUIElement], rows.count == 1, rows[0] == row.element else { return false }
        }
        return true
    }

    private static func element(_ raw: AnyObject) -> AXUIElement? {
        guard CFGetTypeID(raw) == AXUIElementGetTypeID() else { return nil }
        return (raw as! AXUIElement)
    }

    enum Verification { case confirmed, revoked, timedOut }

    static func poll(timeout: TimeInterval = 0.35, allowed: () -> Bool, test: () -> Bool) -> Verification {
        let deadline = ProcessInfo.processInfo.systemUptime + timeout
        repeat {
            guard allowed() else { return .revoked }
            let matched = test()
            guard allowed() else { return .revoked }
            if matched { return .confirmed }
            if ProcessInfo.processInfo.systemUptime >= deadline { break }
            usleep(10_000)
        } while ProcessInfo.processInfo.systemUptime < deadline
        return allowed() ? .timedOut : .revoked
    }

    func select(allowed: () -> Bool) -> Bool {
        window = app.node(kAXMainWindowAttribute)
        guard label.pid == process.pid, row.pid == process.pid, outline.pid == process.pid,
              !label.isSecure, let value = label.value, !value.isEmpty, bound(), allowed(),
              row.set(kAXSelectedAttribute, kCFBooleanTrue) else { return false }
        original = value
        return Self.poll(allowed: allowed) { bound(selected: true) && label.value == value } == .confirmed
    }

    private static func unselectedSuffix(_ original: String, _ range: NSRange) -> String? {
        guard range.location == 0, range.length > 0, let span = Range(range, in: original) else { return nil }
        let suffix = String(original[span.upperBound...])
        return suffix.isEmpty || suffix.hasPrefix(".") ? suffix : nil
    }

    static func replacement(original: String, range: NSRange, text: String) -> String? {
        guard !text.isEmpty, text != ".", text != "..",
              text.rangeOfCharacter(from: .controlCharacters.union(CharacterSet(charactersIn: "/:"))) == nil,
              let suffix = unselectedSuffix(original, range) else { return nil }
        return !suffix.isEmpty && text.hasSuffix(suffix) ? text : text + suffix
    }

    enum Edit { case insert, alreadyApplied }

    // Planning can end between typing a name and committing it. A repeated
    // replacement is satisfied only by the exact, still-pending edit.
    static func edit(original: String, current: String?, pending: String?, desired: String) -> Edit? {
        if let pending {
            return pending == desired && current == pending ? .alreadyApplied : nil
        }
        return current == original ? .insert : nil
    }

    static func isEditor(_ node: AXUIElement, read: (AXUIElement, [String]) -> [AnyObject]?) -> Bool {
        guard let attrs = read(node, [kAXRoleAttribute, kAXSubroleAttribute, kAXEnabledAttribute, kAXParentAttribute]),
              let role = attrs[0] as? String, role == "AXTextField",
              !ElementContext.isSecure(role: role, subrole: attrs[1] as? String ?? ""),
              attrs[2] as? Bool != false, let parent = element(attrs[3]),
              let roleOfParent = read(parent, [kAXRoleAttribute])?.first as? String else { return false }
        return roleOfParent == "AXApplication"
    }

    private func active(_ node: AXNode) -> Bool {
        let reader = AXAttributeReader(pid: process.pid, purpose: .inputValidation)
        return !CFEqual(node.element, label.element) && Self.isEditor(node.element, read: reader.read) &&
            bound(selected: true, focus: node, using: reader)
    }

    private func findEditor() -> Bool {
        guard let node = app.focused, active(node), node.value == original,
              node.isSettable(kAXSelectedTextAttribute), let range = Executor.AXTextField(node).readRange(),
              Self.unselectedSuffix(original, range) != nil else { return false }
        editor = node
        selection = range
        replaceRange = range
        return true
    }

    func handle(_ cmd: Command, planned: [OSEvent], executor: Executor, allowed: @escaping () -> Bool) -> ExecOutcome? {
        func fail(_ reason: String) -> ExecOutcome { ExecOutcome(ok: false, error: reason, via: "none") }
        func ensureEditor(_ node: AXNode) -> Bool {
            if active(node) { return true }
            guard !attemptedRestore, let window else { return false }
            attemptedRestore = true
            let permitted = { [self] in
                allowed() && executor.frontmostPID() == process.pid && executor.targetPID(at: nil) == process.pid
            }
            guard InputFocusRecovery.restore(process: process, window: window.element, control: node.element,
                                             allowed: permitted, stillValid: {
                let reader = AXAttributeReader(pid: process.pid, purpose: .inputValidation)
                return bound(selected: true, using: reader) && Self.isEditor(node.element, read: reader.read)
            }) else { return false }
            return permitted() && active(node)
        }
        switch cmd {
        case .press(let keys) where keys == ["return"]:
            // Exactly one PID-targeted Return per user command. While editing,
            // AXFocusedWindow is a transient window. AXMainWindow must not change.
            let starting = editor == nil
            func ready() -> Bool {
                guard allowed() else { return false }
                if let editor {
                    return ensureEditor(editor) && editor.value == (expected ?? original)
                }
                return bound(selected: true, requireFocusedWindow: true) && label.value == original
            }
            let t = executor.clock.now()
            guard ready() else { return fail("selection_unverified") }
            do {
                try executor.postAll(planned, to: .process(process.pid), beforeKey: ready)
            } catch { return fail("finder_return_unverified") }
            let result = Self.poll(allowed: allowed) {
                guard let editor else { return findEditor() }
                guard bound(), let focused = app.focused else { return false }
                return !CFEqual(focused.element, editor.element)
            }
            switch result {
            case .revoked: return fail("finder_input_revoked")
            case .timedOut: return fail(starting ? "finder_editor_unverified" : "finder_commit_unverified")
            case .confirmed: finished = !starting
            }
            return ExecOutcome(ok: true, via: "pid-events", postedAt: t, planned: planned)

        case .press(let keys) where Executor.isSelectAll(keys, held: HeldState()) && editor != nil:
            guard let editor, expected == nil, ensureEditor(editor), editor.value == original else {
                return fail("selection_unverified")
            }
            let field = Executor.AXTextField(editor)
            let all = NSRange(location: 0, length: original.utf16.count)
            let t = executor.clock.now()
            guard allowed(), field.setRange(all), field.readRange() == all else { return fail("selection_unverified") }
            replaceRange = all
            return ExecOutcome(ok: true, via: "ax-select-all", postedAt: t, planned: planned)

        case .type(let text):
            guard let editor, let selection, ensureEditor(editor),
                  let value = Self.replacement(original: original, range: selection, text: text),
                  let edit = Self.edit(original: original, current: editor.value, pending: expected, desired: value) else {
                return fail("selection_unverified")
            }
            if edit == .alreadyApplied {
                guard active(editor), editor.value == value, allowed() else { return fail("selection_unverified") }
                return ExecOutcome(ok: true, via: "noop", postedAt: executor.clock.now())
            }
            let field = Executor.AXTextField(editor)
            guard let current = field.readRange(), current == replaceRange,
                  let suffix = Self.unselectedSuffix(original, current) else { return fail("selection_unverified") }
            let insert = String(value.dropLast(suffix.count))
            let t = executor.clock.now()
            guard !insert.isEmpty, active(editor), editor.value == original, field.readRange() == current,
                  allowed(), field.set(kAXSelectedTextAttribute, insert),
                  executor.waitForAXValue(field, matching: { $0 == value }) != nil, active(editor) else {
                return fail("replacement_unverified")
            }
            expected = value
            return ExecOutcome(ok: true, via: "ax-insert", postedAt: t, planned: planned)

        default:
            return nil
        }
    }
}
