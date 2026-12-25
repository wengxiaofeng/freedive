import ApplicationServices
import Darwin
import FreefallCore

/// Restore only a previously verified control in the same active window.
/// Missing keyboard focus is distinct from a different field or an AX error.
/// Never activate an app, click a location, or repeat any text or keys.
enum InputFocusRecovery {
    enum Focus { case target, vacant, blocked }

    static func classify(_ value: AnyObject, window: AXUIElement, control: AXUIElement) -> Focus {
        if let error = AXAttributeReader.attributeError(value) {
            return vacant(error, element: nil, window: window) ? .vacant : .blocked
        }
        guard CFGetTypeID(value) == AXUIElementGetTypeID() else { return .blocked }
        if CFEqual(value, control) { return .target }
        return vacant(.success, element: value, window: window) ? .vacant : .blocked
    }

    static func vacant(_ result: AXError, element: CFTypeRef?, window: AXUIElement) -> Bool {
        if result == .noValue { return element == nil }
        guard result == .success, let element else { return false }
        return CFEqual(element, window)
    }

    /// Let a transient gap resolve naturally. Only two consecutive vacant
    /// samples permit one focus request. After that, only read the result.
    static func settle(allowed: () -> Bool, sample: () -> Focus, request: () -> Bool,
                       pause: () -> Void = { usleep(8_000) }) -> Bool {
        for attempt in 0...5 {
            guard allowed() else { return false }
            let focus = sample()
            guard allowed() else { return false }
            switch focus {
            case .blocked: return false
            case .target: return true
            case .vacant:
                if attempt == 1 {
                    guard request() else { return false }
                } else if attempt < 5 {
                    pause()
                }
            }
        }
        return false
    }

    static func restore(process: ProcessIdentity, window: AXUIElement, control: AXUIElement,
                        allowed: () -> Bool, stillValid: () -> Bool) -> Bool {
        let app = AXUIElementCreateApplication(process.pid)
        let reader = AXAttributeReader(pid: process.pid, purpose: .inputValidation)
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
        guard node.pid == process.pid else { return false }
        var writable = false
        return settle(allowed: { reader.inTime && allowed() && ProcessIdentity.of(process.pid) == process }, sample: {
            guard sameWindow(), stillValid(),
                  let state = reader.read(control, [kAXRoleAttribute, kAXSubroleAttribute, kAXEnabledAttribute]),
                  let role = state[0] as? String, state[2] as? Bool == true,
                  !ElementContext.isSecure(role: role, subrole: state[1] as? String ?? "") else { return .blocked }
            writable = node.isSettable(kAXFocusedAttribute)
            // Recheck window and focus together after the control reads.
            guard let appState = reader.read(app, [kAXFrontmostAttribute, kAXMainWindowAttribute,
                                                  kAXFocusedWindowAttribute, kAXFocusedUIElementAttribute]),
                  appState[0] as? Bool == true, CFEqual(appState[1], window), CFEqual(appState[2], window)
            else { return .blocked }
            return classify(appState[3], window: window, control: control)
        }, request: {
            writable && node.set(kAXFocusedAttribute, kCFBooleanTrue)
        })
    }
}
