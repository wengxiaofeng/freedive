import AppKit
import ApplicationServices
import FreefallCore
import os

/// Native tab strips may sit beside a large web view, under a transparent
/// sibling, or outside the app's AX hit-test path. Search only native chrome.
/// A match binds a specific control, never a reusable screen coordinate.
enum NativeTabs {
    private static let log = Logger(subsystem: "ai.freefall.app", category: "NativeTabs")

    /// Local only. An app name is not authority to search another process.
    /// The same user task may poll the just-opened process while its window
    /// is starting. A successful lookup exchanges this for one exact Match.
    struct Launch {
        let commandID: String
        let app: String
        let process: ProcessIdentity
        let postedAt: Double
        let expires: Double
        let speech: UInt64
        private(set) var label: String?

        mutating func bind(_ query: AXQuery, lastCommand: String?, captured: Double?, now: Double,
                           speech: UInt64, privateProcess: ProcessIdentity?) -> Bool {
            guard query.open_cmd_id == commandID, commandID == lastCommand, query.app == app,
                  let name = query.tab_label, !name.isEmpty, label == nil || label == name,
                  let captured, captured > postedAt, now < expires, speech == self.speech,
                  privateProcess == nil || privateProcess == process else { return false }
            label = name
            return true
        }
    }

    struct Match {
        let process: ProcessIdentity
        let window: AXNode
        let windowID: CGWindowID
        let node: AXNode
        let rect: CGRect
        let element: AXElementInfo
        let mapping: Mapping

        var selected: Bool { element.value == "1" }

        func sameControl(as other: Match) -> Bool {
            process == other.process && windowID == other.windowID &&
                CFEqual(window.element, other.window.element) && CFEqual(node.element, other.node.element) &&
                rect == other.rect && element.label == other.element.label
        }
    }

    enum Result {
        case match(Match), ambiguous, unavailable, missing
        var status: String {
            switch self {
            case .match(let m): return m.selected ? "selected" : "found"
            case .ambiguous: return "ambiguous"
            case .unavailable: return "unavailable"
            case .missing: return "missing"
            }
        }
    }

    /// Screen sharing can show a sidebar beside or behind the key window.
    /// Only consider processes with uncovered pixels on the shared display.
    /// A window excluded from capture may obscure others but is never read.
    static func visiblePIDs(in rows: [[String: Any]], display: CGRect, own: pid_t) -> [pid_t] {
        var above: [CGRect] = [], pids: [pid_t] = []
        for row in rows {
            guard row[kCGWindowLayer as String] as? Int == 0,
                  (row[kCGWindowAlpha as String] as? NSNumber)?.doubleValue ?? 1 > 0,
                  let pid = row[kCGWindowOwnerPID as String] as? pid_t, pid > 0, pid != own,
                  let bounds = row[kCGWindowBounds as String] as? NSDictionary,
                  let rect = CGRect(dictionaryRepresentation: bounds), rect.intersects(display) else { continue }
            let clipped = rect.intersection(display)
            defer { above.append(clipped) }
            guard !pids.contains(pid), row[kCGWindowSharingState as String] as? Int != 0,
                  PasswordManagers.visibleParts(clipped, above: above).contains(where: { $0.width >= 12 && $0.height >= 12 })
            else { continue }
            pids.append(pid)
        }
        return pids
    }

    /// AX and Quartz can round a Retina window's edges differently. A
    /// second window of the same process must not cover the chosen tab.
    static func sameWindow(_ ax: CGRect, _ quartz: CGRect) -> Bool {
        abs(ax.minX - quartz.minX) <= 1 && abs(ax.minY - quartz.minY) <= 1 &&
            abs(ax.maxX - quartz.maxX) <= 1 && abs(ax.maxY - quartz.maxY) <= 1
    }

    /// A tab group can also contain the current page and its form fields.
    /// Only a direct child can inherit the group’s tab semantics.
    static func isTab(role: String, subrole: String, parentRole: String) -> Bool {
        role == "AXTab" || role == "AXTabButton" ||
            (role == "AXRadioButton" && (parentRole == "AXTabGroup" || subrole == "AXTabButton")) ||
            (role == "AXButton" && subrole == "AXTabButton")
    }

    static func accepts(_ cmd: WireCommand, _ command: Command, id: String, element: AXElementInfo) -> Bool {
        guard cmd.tab_query_id == id, !id.isEmpty, cmd.mode == "background",
              cmd.element == nil, cmd.image == nil,
              case .click(let x, let y, .left, 1) = command else { return false }
        if let target = cmd.target, target.x != Double(x) || target.y != Double(y) { return false }
        return x == element.x + element.w / 2 && y == element.y + element.h / 2
    }

    static func selection(value: String?, selected: Bool?) -> Bool? {
        switch value {
        case "1", "true": return true
        case "0", "false": return false
        default: return selected
        }
    }

    private static func selection(_ n: AXNode) -> Bool? {
        selection(value: n.value, selected: n.attr(kAXSelectedAttribute) as? Bool)
    }

    static func lookup(_ label: String, mapping m: Mapping, target: String?, bound: ProcessIdentity?) -> Result {
        let deadline = ProcessInfo.processInfo.systemUptime + 0.9
        if let target {
            guard let app = AXSearch.app(target: target, bound: bound), app.isFinishedLaunching,
                  !PasswordManagers.matches(bundleID: app.bundleIdentifier, appName: app.localizedName, title: nil)
            else { return .unavailable }
            let result = search(app, label: label, mapping: m, targeted: true, deadline: deadline)
            if let bound, case .match(let match) = result {
                guard match.process == bound, ProcessIdentity.of(bound.pid) == bound else { return .unavailable }
            }
            return result
        }
        guard let rows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
            as? [[String: Any]] else { return .unavailable }
        let display = CGRect(x: m.display.x, y: m.display.y, width: m.display.widthPt, height: m.display.heightPt)
        let pids = visiblePIDs(in: rows, display: display, own: getpid())
        var found: Match?
        for pid in pids {
            guard let app = NSRunningApplication(processIdentifier: pid), app.activationPolicy == .regular,
                  !app.isHidden, !PasswordManagers.matches(bundleID: app.bundleIdentifier, appName: app.localizedName, title: nil)
            else { continue }
            guard ProcessInfo.processInfo.systemUptime < deadline else { return .unavailable }
            let result = search(app, label: label, mapping: m, targeted: false, deadline: deadline)
            switch result {
            case .match(let match):
                guard found == nil else { return .ambiguous }
                found = match
            case .ambiguous: return .ambiguous
            case .unavailable: return .unavailable
            case .missing: continue
            }
        }
        return found.map(Result.match) ?? .missing
    }

    private static func search(_ app: NSRunningApplication, label: String, mapping m: Mapping,
                               targeted: Bool, deadline: Double) -> Result {
        guard app.processIdentifier != getpid(), !app.isHidden,
              let process = ProcessIdentity.of(app.processIdentifier) else { return .unavailable }
        let pid = process.pid
        var index = 0, tabs = 0
        defer { log.info("Tab lookup visited \(index) native nodes, \(tabs) tabs") }
        let root = AXNode.application(pid: pid)
        AXUIElementSetMessagingTimeout(root.element, 0.2)
        guard let window = root.node(kAXFocusedWindowAttribute) ?? root.node(kAXMainWindowAttribute) ?? root.windows.first,
              window.pid == pid, let frame = window.frame,
              !PasswordManagers.matches(bundleID: app.bundleIdentifier, appName: app.localizedName, title: window.title),
              window.role == "AXWindow", window.subrole != "AXDialog",
              (window.attr(kAXModalAttribute) as? Bool) != true else { return .unavailable }
        var queue = [(window, "")]
        var found: Match?
        while index < queue.count {
            guard ProcessInfo.processInfo.systemUptime < deadline else { return .unavailable }
            let (node, parentRole) = queue[index]
            index += 1
            let role = node.role
            if role.isEmpty || ["AXSheet", "AXDialog"].contains(role) { return .unavailable }
            if ["AXWebArea", "AXStaticText", "AXImage", "AXMenu", "AXMenuBar", "AXTable", "AXOutline",
                "AXList", "AXSecureTextField"].contains(role) || AXNode.textRoles.contains(role) { continue }
            if isTab(role: role, subrole: node.subrole, parentRole: parentRole) {
                tabs += 1
                guard node.pid == pid, node.title == label || node.label == label else { continue }
                guard let rect = node.frame, rect.width > 1, rect.height > 1, frame.contains(rect),
                      let r = AXSearch.shotRect(rect, m), m.display.contains(rect.midX, rect.midY) else { return .unavailable }
                let center = CGPoint(x: rect.midX, y: rect.midY)
                guard targeted || Apps.pidAt(center, excluding: [getpid()]) == pid else { return .unavailable }
                guard found == nil else { return .ambiguous }
                guard node.enabled, let selected = selection(node),
                      let hit = CGEventPoster.window(pid: pid, at: center), sameWindow(frame, hit.frame) else { return .unavailable }
                let element = AXElementInfo(role: "AXTab", label: label, value: selected ? "1" : "0",
                                            x: r.x, y: r.y, w: r.w, h: r.h)
                found = Match(process: process, window: window, windowID: hit.id, node: node, rect: rect,
                              element: element, mapping: m)
                continue
            }
            var value: CFTypeRef?
            let error = AXUIElementCopyAttributeValue(node.element, kAXChildrenAttribute as CFString, &value)
            if error == .attributeUnsupported || error == .noValue { continue }
            guard error == .success, let children = value as? [AXUIElement] else { return .unavailable }
            guard children.count <= 600 - queue.count else { return .unavailable }
            queue.append(contentsOf: children.map { (AXNode($0), role) })
        }
        guard index > 1 else { return .unavailable }
        return found.map(Result.match) ?? .missing
    }

    /// Read-back is the receipt. An AX success return alone is insufficient.
    /// Do not fall through to a second action when delivery is uncertain.
    static func verify(allowed: () -> Bool, selected: () -> Bool?, press: () -> Void,
                       pause: () -> Void = { Thread.sleep(forTimeInterval: 0.05) }) -> ExecOutcome {
        let stale = ExecOutcome(ok: false, error: "stale_target", via: "none")
        let ok = ExecOutcome(ok: true, via: "ax-tab", observed: ["tab_selected": "1"])
        guard let initial = selected(), allowed() else { return stale }
        if initial { return ok }
        press()
        let deadline = ProcessInfo.processInfo.systemUptime + 1
        for _ in 0..<20 where ProcessInfo.processInfo.systemUptime < deadline {
            pause()
            if selected() == true { return ok }
        }
        return ExecOutcome(ok: false, error: "ax_press_unconfirmed", via: "ax-tab")
    }

    static func press(_ match: Match, target: String?, allowed: () -> Bool) -> ExecOutcome {
        guard let label = match.element.label, allowed(),
              case .match(let current) = lookup(label, mapping: match.mapping, target: target, bound: match.process),
              match.sameControl(as: current) else { return ExecOutcome(ok: false, error: "stale_target", via: "none") }
        let node = current.node
        AXUIElementSetMessagingTimeout(node.element, 0.2)
        let action: () -> Void
        if node.actions.contains(kAXPressAction) {
            log.info("Selecting tab via AXPress")
            action = { node.perform(kAXPressAction) }
        } else if node.isSettable(kAXSelectedAttribute) {
            log.info("Selecting tab via AXSelected")
            action = { node.set(kAXSelectedAttribute, kCFBooleanTrue) }
        } else if node.isSettable(kAXValueAttribute) {
            log.info("Selecting tab via AXValue")
            action = { node.set(kAXValueAttribute, kCFBooleanTrue) }
        } else {
            return ExecOutcome(ok: false, error: "ax_tab_unsupported", via: "none")
        }
        let center = CGPoint(x: match.rect.midX, y: match.rect.midY)
        return verify(allowed: {
            node.enabled && node.frame == match.rect && ProcessIdentity.of(node.pid) == match.process &&
                CGEventPoster.windowID(pid: match.process.pid, at: center) == match.windowID &&
                (target != nil || Apps.pidAt(center, excluding: [getpid()]) == match.process.pid) && allowed()
        }, selected: {
            guard node.title == label || node.label == label else { return nil }
            return selection(node)
        }, press: action)
    }
}
