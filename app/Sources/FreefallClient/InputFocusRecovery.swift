import ApplicationServices
import FreefallCore

/// Restore only a previously verified control in the same active window.
/// Missing keyboard focus is distinct from a different field or an AX error.
/// Never activate an app, click a location, or repeat any text or keys.
enum InputFocusRecovery {
    static func vacant(_ result: AXError, element: CFTypeRef?, window: AXUIElement) -> Bool {
        if result == .noValue { return element == nil }
        guard result == .success, let element else { return false }
        return CFEqual(element, window)
    }

    static func restore(process: ProcessIdentity, window: AXUIElement, control: AXUIElement,
                        allowed: () -> Bool, stillValid: () -> Bool) -> Bool {
        let app = AXUIElementCreateApplication(process.pid)
        let reader = AXAttributeReader(pid: process.pid)
        let node = AXNode(control)
        func sameWindow() -> Bool {
            guard allowed(), ProcessIdentity.of(process.pid) == process,
                  let state = reader.read(app, [kAXFrontmostAttribute, kAXMainWindowAttribute, kAXFocusedWindowAttribute]),
                  state[0] as? Bool == true, CFEqual(state[1], window), CFEqual(state[2], window),
                  let win = reader.read(window, [kAXSubroleAttribute, kAXModalAttribute, kAXChildrenAttribute, "AXSheets"]),
                  win[0] as? String == "AXStandardWindow", win[1] as? Bool == false,
                  let children = win[2] as? [AXUIElement], children.count <= 64,
                  (win[3] as? [AXUIElement] ?? []).isEmpty else { return false }
            for child in children {
                guard let role = reader.read(child, [kAXRoleAttribute])?.first as? String,
                      !["AXSheet", "AXPopover", "AXDialog", "AXMenu"].contains(role) else { return false }
            }
            return true
        }
        guard node.pid == process.pid, sameWindow(), stillValid(), node.isSettable(kAXFocusedAttribute),
              let state = reader.read(control, [kAXRoleAttribute, kAXSubroleAttribute, kAXEnabledAttribute]),
              let role = state[0] as? String, state[2] as? Bool == true,
              !ElementContext.isSecure(role: role, subrole: state[1] as? String ?? "") else { return false }
        var focus: CFTypeRef?
        let result = AXUIElementCopyAttributeValue(app, kAXFocusedUIElementAttribute as CFString, &focus)
        guard vacant(result, element: focus, window: window), reader.inTime, allowed(),
              node.set(kAXFocusedAttribute, kCFBooleanTrue), sameWindow(),
              let after = reader.read(app, [kAXFocusedUIElementAttribute]), CFEqual(after[0], control)
        else { return false }
        return reader.inTime && allowed()
    }
}
