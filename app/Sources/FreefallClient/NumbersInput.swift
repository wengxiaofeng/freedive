import AppKit
import ApplicationServices
import FreefallCore

/// A rectangular block typed into a Numbers table. Text in a normal editor
/// (including a text box on the sheet) must keep its literal tabs and lines.
struct NumbersInput {
    enum Refusal: String, Error {
        case malformed = "spreadsheet_invalid_tsv"
        case formula = "spreadsheet_formula_refused"
        case tooLarge = "spreadsheet_block_too_large"
    }

    let rows: [[String]]
    var width: Int { rows[0].count }

    /// Validate the entire block before the first keystroke. A stray empty
    /// line must not advance into cells outside the intended rectangle.
    init(_ text: String) throws {
        guard text.count <= CommandParser.maxTypeChars else { throw Refusal.tooLarge }
        var lines = text.replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n").components(separatedBy: "\n")
        if lines.last == "" { lines.removeLast() }
        let values = lines.map { $0.components(separatedBy: "\t") }
        guard let n = values.first?.count, n > 1, values.allSatisfy({ $0.count == n }),
              values.joined().contains(where: { !$0.isEmpty }) else {
            throw Refusal.malformed
        }
        // Keep a single command well within the input acknowledgement timeout.
        guard n * values.count <= 128 else { throw Refusal.tooLarge }
        for cell in values.joined() {
            guard cell.rangeOfCharacter(from: .controlCharacters.union(.newlines)) == nil,
                  cell.allSatisfy({ $0.utf16.count <= EventPlanner.typeChunk }) else { throw Refusal.malformed }
            let plain = cell.precomposedStringWithCompatibilityMapping.trimmingCharacters(in: .whitespacesAndNewlines)
            if let first = plain.unicodeScalars.first, "=+-@−".unicodeScalars.contains(first),
               plain.range(of: #"^[+-]?[0-9]+(?:\.[0-9]+)?$"#, options: .regularExpression) == nil {
                throw Refusal.formula
            }
        }
        rows = values
    }

    /// Numbers can skip header columns on Tab/Return. Explicit arrows
    /// commit the edit and keep the selection within the supplied block.
    /// Empty entries only move the selection; never delete existing data.
    func plan() throws -> [OSEvent] {
        var events: [OSEvent] = []
        var held = HeldState()
        func arrow(_ key: String) throws {
            events += try EventPlanner.plan(.press(keys: [key]), mapping: nil, held: &held)
            events.append(OSEvent(.sleep, ms: 16))
        }
        for (r, row) in rows.enumerated() {
            if r > 0 {
                try arrow("down")
                for _ in 1..<width { try arrow("left") }
            }
            for (c, text) in row.enumerated() {
                if c > 0 { try arrow("right") }
                if !text.isEmpty {
                    events += try EventPlanner.plan(.type(text: text), mapping: nil, held: &held)
                    events.append(OSEvent(.sleep, ms: 16))
                }
            }
        }
        if rows.last?.last != "" { try arrow("left") }
        return events
    }

    enum Target {
        case ordinary
        case unavailable
        case grid(ProcessIdentity, current: () -> Bool, restore: ((_ allowed: () -> Bool) -> Bool)? = nil)
    }

    static func isNumbers(_ bundle: String?) -> Bool {
        switch bundle?.lowercased() {
        case "com.apple.numbers", "com.apple.iwork.numbers": return true
        default: return false
        }
    }

    static func matchesCanvas(childRoles: [String]) -> Bool {
        childRoles == ["AXScrollBar", "AXScrollBar"]
    }

    enum Focus: Equatable {
        case ordinary, unavailable
        case grid(window: AXUIElement, canvas: AXUIElement)
    }

    /// Each input event gets a fresh, bounded validation. Group attributes
    /// by element to reduce synchronous AX traffic while Numbers is editing.
    /// Only the reader can retry a transient request. No input is retried.
    struct Probe {
        let app: AXUIElement
        let read: (AXUIElement, [String]) -> [AnyObject]?

        private func element(_ value: AnyObject) -> AXUIElement? {
            guard CFGetTypeID(value) == AXUIElementGetTypeID() else { return nil }
            return (value as! AXUIElement)
        }

        private func context() -> (focus: AXUIElement, window: AXUIElement?)? {
            guard let attrs = read(app, [kAXFocusedUIElementAttribute, kAXFocusedWindowAttribute, kAXMainWindowAttribute]),
                  let focus = element(attrs[0]) else { return nil }
            return (focus, element(attrs[1]) ?? element(attrs[2]))
        }

        func check() -> Focus {
            guard let before = context(),
                  let field = read(before.focus, [kAXRoleAttribute, kAXSubroleAttribute, kAXEnabledAttribute]),
                  let role = field[0] as? String,
                  !ElementContext.isSecure(role: role, subrole: field[1] as? String ?? ""),
                  field[2] as? Bool != false else { return .unavailable }
            if AXNode.textRoles.contains(role) { return .ordinary }
            guard let window = before.window,
                  let win = read(window, [kAXRoleAttribute, kAXSubroleAttribute, kAXModalAttribute, "AXSheets"]),
                  win[0] as? String == "AXWindow", win[1] as? String == "AXStandardWindow",
                  win[2] as? Bool != true, (win[3] as? [AXUIElement] ?? []).isEmpty,
                  let grid = canvas(before.focus, role: role, in: window),
                  let after = context(), after.window == window, after.focus == before.focus else { return .unavailable }
            return .grid(window: window, canvas: grid)
        }

        /// Numbers 16 exposes the worksheet as a scroll area in two split
        /// groups. Ask for children only on that path, never on a huge table.
        fileprivate func canvas(_ focus: AXUIElement, role: String, in window: AXUIElement) -> AXUIElement? {
            if role == "AXScrollArea" {
                guard let area = read(focus, [kAXChildrenAttribute, kAXParentAttribute]),
                      let bars = area[0] as? [AXUIElement], bars.count == 2,
                      NumbersInput.matchesCanvas(childRoles: bars.map { read($0, [kAXRoleAttribute])?.first as? String ?? "" }),
                      let a = element(area[1]), let inner = read(a, [kAXRoleAttribute, kAXParentAttribute]),
                      inner[0] as? String == "AXSplitGroup",
                      let b = element(inner[1]), let outer = read(b, [kAXRoleAttribute, kAXParentAttribute]),
                      outer[0] as? String == "AXSplitGroup", element(outer[1]) == window else { return nil }
                return focus
            }
            guard role == "AXTable" || role == "AXCell" else { return nil }
            var node = focus
            for _ in 0..<4 {
                guard let attrs = read(node, [kAXRoleAttribute, kAXParentAttribute]) else { return nil }
                if attrs[0] as? String == "AXTable" {
                    guard let table = read(node, [kAXWindowAttribute, kAXSelectedCellsAttribute]),
                          element(table[0]) == window,
                          let cells = table[1] as? [AXUIElement], cells.count == 1,
                          role != "AXCell" || cells[0] == focus else { return nil }
                    return node
                }
                guard let parent = element(attrs[1]) else { return nil }
                node = parent
            }
            return nil
        }
    }

    static func target(_ pid: pid_t) -> Target {
        guard isNumbers(NSRunningApplication(processIdentifier: pid)?.bundleIdentifier) else { return .ordinary }
        guard let process = ProcessIdentity.of(pid) else { return .unavailable }
        let app = AXUIElementCreateApplication(pid)
        func sample() -> Focus {
            let reader = AXAttributeReader(pid: pid, purpose: .inputValidation)
            let result = Probe(app: app, read: reader.read).check()
            guard reader.inTime, ProcessIdentity.of(pid) == process else { return .unavailable }
            return result
        }
        let initial = sample()
        switch initial {
        case .ordinary: return .ordinary
        case .unavailable: return .unavailable
        case .grid(let window, let grid):
            return .grid(process, current: { sample() == initial }, restore: { allowed in
                InputFocusRecovery.restore(process: process, window: window, control: grid, allowed: allowed) {
                    let reader = AXAttributeReader(pid: pid, purpose: .inputValidation)
                    guard let role = reader.read(grid, [kAXRoleAttribute])?.first as? String,
                          role == "AXScrollArea" || role == "AXTable" else { return false }
                    return Probe(app: app, read: reader.read).canvas(grid, role: role, in: window) == grid
                }
            })
        }
    }
}
