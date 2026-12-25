import AppKit
import ApplicationServices
import FreefallCore

/// In an AppKit file panel, a column-view folder label can report AXTextField.
/// Focusing it can start a rename. Mouse events posted to the host process may
/// never reach the sheet. Open only a directory advertised by the clicked row.
struct PanelDirectory {
    let current: () -> Bool
    let perform: () -> Void
    let selected: () -> Bool
    var locationMatches: () -> Bool = { false }

    static func accepts(_ command: Command) -> Bool {
        switch command {
        case .double, .click(_, _, .left, 1), .click(_, _, .left, 2): return true
        default: return false
        }
    }

    /// Some panels change columns despite an AX error. Check the live selection
    /// before acknowledging, and never post a second click after an uncertain open.
    func open(allowed: () -> Bool, pause: () -> Void = { usleep(25_000) }) -> Bool {
        let alreadySelected = selected()
        guard current(), allowed() else { return false }
        perform()
        for attempt in 0...10 {
            if attempt > 0 { pause() }
            guard allowed() else { return false }
            // A parent column can stay highlighted while a deeper folder is open.
            if selected(), !alreadySelected || locationMatches() { return allowed() }
        }
        return false
    }

    static func rowContains(_ point: CGPoint, row: CGRect, column: CGRect) -> Bool {
        // AXGroup omits the icon and the trailing disclosure area of the row.
        column.contains(point) && column.contains(row) && point.y >= row.minY && point.y < row.maxY
    }

    static func directory(_ url: URL?, isPackage: (String) -> Bool = NSWorkspace.shared.isFilePackage(atPath:)) -> Bool {
        guard let url, url.isFileURL, url.hasDirectoryPath,
              url.host == nil || url.host == "" || url.host == "localhost" else { return false }
        // A package also has a trailing slash. A single click on a document
        // or application package must not become an open action.
        return !isPackage(url.path)
    }

    static func sidebar(_ scroll: CGRect, in sheet: CGRect) -> Bool {
        abs(scroll.minY - sheet.minY) <= 2 && abs(scroll.maxY - sheet.maxY) <= 2
            && (abs(scroll.minX - sheet.minX) <= 2 || abs(scroll.maxX - sheet.maxX) <= 2)
            && scroll.width < sheet.width / 2
    }

    static func hit(app: AXNode, pid: pid_t, point: CGPoint) -> Self? {
        guard let sheet = app.node(kAXFocusedWindowAttribute), sheet.role == "AXSheet",
              sheet.pid == pid, let sheetBox = sheet.frame, sheetBox.contains(point) else { return nil }
        func sameSheet() -> Bool {
            guard let focus = app.node(kAXFocusedWindowAttribute) else { return false }
            return CFEqual(focus.element, sheet.element)
        }
        func location(_ name: String?, url: URL? = nil) -> Bool {
            guard let name, !name.isEmpty else { return false }
            for split in sheet.children where split.role == "AXSplitGroup" {
                for popup in split.children where popup.role == "AXPopUpButton" && popup.value == name {
                    if let path = popup.attr(kAXURLAttribute) as? URL, let url { return path == url }
                    return true
                }
            }
            return false
        }
        // A direct hit test often returns only AXSplitGroup. Restrict the walk
        // to a file column or a visible location in the sheet's sidebar.
        let deadline = ProcessInfo.processInfo.systemUptime + 0.15
        var stack = [(sheet, false)]
        var budget = 256
        var match: Self?
        while let (node, inBrowser) = stack.popLast() {
            budget -= 1
            guard budget >= 0, ProcessInfo.processInfo.systemUptime < deadline else { return nil }
            guard node.pid == pid, let box = node.frame, box.contains(point) else { continue }
            switch node.role {
            case "AXSheet", "AXSplitGroup", "AXScrollArea", "AXGroup", "AXBrowser":
                let browser = inBrowser || node.role == "AXBrowser"
                stack += node.children.map { ($0, browser) }
            case "AXOutline" where !inBrowser:
                guard let scroll = node.parent, scroll.role == "AXScrollArea",
                      let clip = scroll.frame, sidebar(clip, in: sheetBox),
                      let rows = node.attr(kAXVisibleRowsAttribute) as? [AXUIElement] else { continue }
                for row in rows.prefix(64).map(AXNode.init) {
                    guard ProcessInfo.processInfo.systemUptime < deadline else { return nil }
                    guard let frame = row.frame, frame.contains(point), row.pid == pid,
                          row.role == "AXRow", row.enabled, row.isSettable(kAXSelectedAttribute),
                          let cell = row.children.first(where: { $0.role == "AXCell" && $0.enabled && $0.actions.contains("AXOpen") }),
                          let label = cell.children.first(where: { $0.role == "AXStaticText" }),
                          let name = label.value, !name.isEmpty else { continue }
                    guard match == nil else { return nil }
                    match = Self(current: {
                        sameSheet() && row.frame == frame && scroll.frame == clip && label.value == name
                    }, perform: {
                        row.set(kAXSelectedAttribute, kCFBooleanTrue)
                    }, selected: {
                        guard sameSheet(), let selected = node.attr(kAXSelectedRowsAttribute) as? [AXUIElement] else { return false }
                        return selected.count == 1 && CFEqual(selected[0], row.element) && label.value == name
                    }, locationMatches: { location(name) })
                }
            case "AXList" where inBrowser:
                let visible = (node.attr(kAXVisibleChildrenAttribute) as? [AXUIElement]) ?? []
                let rows = visible.isEmpty ? node.children : visible.map(AXNode.init)
                for row in rows {
                    budget -= 1
                    guard budget >= 0, ProcessInfo.processInfo.systemUptime < deadline else { return nil }
                    guard let frame = row.frame, rowContains(point, row: frame, column: box),
                          row.pid == pid, row.role == "AXGroup" else { continue }
                    for item in row.children where item.role == "AXTextField" && item.pid == pid {
                        guard let url = item.attr(kAXURLAttribute) as? URL, directory(url),
                              item.enabled, item.actions.contains("AXOpen") else { continue }
                        guard match == nil else { return nil }
                        match = Self(current: {
                            sameSheet() && row.frame == frame && node.frame == box && item.enabled
                                && item.attr(kAXURLAttribute) as? URL == url
                        }, perform: {
                            item.perform("AXOpen")
                        }, selected: {
                            guard sameSheet(), let children = node.attr(kAXSelectedChildrenAttribute) as? [AXUIElement],
                                  children.count == 1, CFEqual(children[0], row.element) else { return false }
                            return item.attr(kAXURLAttribute) as? URL == url
                        }, locationMatches: { location(item.value ?? url.lastPathComponent, url: url) })
                    }
                }
            default: continue
            }
        }
        return match
    }
}
