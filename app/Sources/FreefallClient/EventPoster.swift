import ApplicationServices
import CoreGraphics
import Foundation
import FreefallCore

/// Where OS events go.
public enum PostTarget: Hashable, Sendable {
    /// The HID event stream (drive mode): moves the real pointer.
    case system
    /// One process (background mode): the real pointer does not move.
    case process(pid_t)
}

public protocol EventPoster: AnyObject {
    func post(_ e: OSEvent, to target: PostTarget) throws
    /// Recheck after expensive event preparation, just before delivery.
    /// Cleanup calls the unconditional overload so releases always go out.
    func post(_ e: OSEvent, to target: PostTarget, validating: () throws -> Void) throws
}

public extension EventPoster {
    func post(_ e: OSEvent, to target: PostTarget, validating: () throws -> Void) throws {
        try validating()
        try post(e, to: target)
    }
}

public enum PostError: Error, CustomStringConvertible, Equatable {
    case createFailed(String)
    case noPostAccess
    case noWindow, windowChanged, unsupportedWindowRouting
    public var description: String {
        switch self {
        case .createFailed(let k): return "could not create \(k) event"
        case .noPostAccess: return "no permission to post events (Accessibility)"
        case .noWindow: return "no_target_app"
        case .windowChanged: return "stale_target"
        case .unsupportedWindowRouting: return "background_click_unavailable"
        }
    }
}

/// Records events instead of posting them (dry-run and tests).
public final class RecordingPoster: EventPoster {
    public private(set) var log: [(OSEvent, PostTarget)] = []
    public init() {}
    public func post(_ e: OSEvent, to target: PostTarget) throws { log.append((e, target)) }
    public func clear() { log.removeAll() }
}

/// Builds CGEvents tagged with `Freefall.eventTag` and posts them.
public final class CGEventPoster: EventPoster {
    let source: CGEventSource?
    /// Last position we sent to each target, used for button events without coordinates.
    var lastPoint: [PostTarget: CGPoint] = [:]
    struct MouseWindow: Equatable {
        let id: CGWindowID
        let frame: CGRect
    }
    private var pressed: [PostTarget: MouseWindow] = [:]
    private var hover: [PostTarget: MouseWindow] = [:]
    var windowAt: (pid_t, CGPoint) -> MouseWindow? = CGEventPoster.window

    public init() {
        source = CGEventSource(stateID: .privateState)
        source?.userData = Freefall.eventTag
        // Let our events through right after real user input.
        source?.localEventsSuppressionInterval = 0
    }

    public static var canPost: Bool { CGPreflightPostEventAccess() }

    /// kCGMouseEventWindowUnderMousePointer(ThatCanHandleThisEvent).
    static let windowUnderPointer = CGEventField(rawValue: 91)!
    static let windowThatCanHandle = CGEventField(rawValue: 92)!

    /// Only a real hit is a target. A fallback to the first window can send
    /// the event to another document when this point falls in a gap.
    public static func windowID(pid: pid_t, at p: CGPoint) -> CGWindowID? {
        window(pid: pid, at: p)?.id
    }

    static func window(pid: pid_t, at p: CGPoint) -> MouseWindow? {
        guard let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else {
            return nil
        }
        return window(pid: pid, at: p, in: info)
    }

    static func window(pid: pid_t, at p: CGPoint, in info: [[String: Any]]) -> MouseWindow? {
        for w in info {
            guard (w[kCGWindowOwnerPID as String] as? pid_t) == pid, (w[kCGWindowLayer as String] as? Int) == 0,
                ((w[kCGWindowAlpha as String] as? NSNumber)?.doubleValue ?? 1) > 0,
                let id = w[kCGWindowNumber as String] as? CGWindowID, id != kCGNullWindowID,
                let b = w[kCGWindowBounds as String] as? [String: CGFloat],
                let x = b["X"], let y = b["Y"], let width = b["Width"], let height = b["Height"],
                width > 0, height > 0
            else { continue }
            let r = CGRect(x: x, y: y, width: width, height: height)
            if r.contains(p) { return MouseWindow(id: id, frame: r) }
        }
        return nil
    }

    // A direct PID post skips WindowServer's routing. Fields 91/92 describe
    // the pointer, but AppKit still receives windowNumber=0 without field 51.
    // CoreGraphics exports the window-location setter without a public Swift
    // declaration. Resolve it optionally and fail closed on unsupported OSes.
    typealias SetWindowLocation = @convention(c) (CGEvent, CGPoint) -> Void
    static let setWindowLocation: SetWindowLocation? = {
        guard let handle = dlopen(nil, RTLD_LAZY) else { return nil }
        defer { dlclose(handle) }
        guard let symbol = dlsym(handle, "CGEventSetWindowLocation") else { return nil }
        return unsafeBitCast(symbol, to: SetWindowLocation.self)
    }()

    static func route(_ event: CGEvent, point: CGPoint, window: MouseWindow) throws {
        guard let number = CGEventField(rawValue: 51), let setWindowLocation else {
            throw PostError.unsupportedWindowRouting
        }
        for field in [number, windowUnderPointer, windowThatCanHandle] {
            event.setIntegerValueField(field, value: Int64(window.id))
        }
        // Both locations use top-left Quartz points. Setting event.location
        // after this would invalidate the local coordinates again.
        setWindowLocation(event, CGPoint(x: point.x - window.frame.minX, y: point.y - window.frame.minY))
    }

    func destination(_ kind: OSEvent.Kind, at point: CGPoint, target: PostTarget) throws -> MouseWindow? {
        guard case .process(let pid) = target else { return nil }
        if kind == .mouseUp || kind == .mouseDrag {
            // A drag can leave its originating window. The matching release
            // (including cancellation cleanup) still belongs to that window.
            guard let down = pressed[target] else { throw PostError.noWindow }
            return down
        }
        guard let hit = windowAt(pid, point) else { throw PostError.noWindow }
        if kind == .mouseDown, let previous = hover[target], lastPoint[target] == point, previous != hit {
            throw PostError.windowChanged
        }
        return hit
    }

    /// Remember a button only after delivery. A cancelled down does not own
    /// the matching up, and cancellation cleanup may be the only release.
    func didPost(_ kind: OSEvent.Kind, at point: CGPoint, to target: PostTarget, window: MouseWindow?) {
        lastPoint[target] = point
        switch kind {
        case .mouseMove: hover[target] = window
        case .mouseDown: pressed[target] = window
        case .mouseUp: pressed[target] = nil
        default: break
        }
    }

    func tag(_ ev: CGEvent, flags: UInt64) {
        ev.setIntegerValueField(.eventSourceUserData, value: Freefall.eventTag)
        ev.flags = CGEventFlags(rawValue: flags)
    }

    func deliver(_ ev: CGEvent, _ target: PostTarget) {
        switch target {
        case .system: ev.post(tap: .cghidEventTap)
        case .process(let pid): ev.postToPid(pid)
        }
    }

    func mouseTypes(_ b: MouseButton) -> (down: CGEventType, up: CGEventType, drag: CGEventType, cg: CGMouseButton) {
        switch b {
        case .left: return (.leftMouseDown, .leftMouseUp, .leftMouseDragged, .left)
        case .right: return (.rightMouseDown, .rightMouseUp, .rightMouseDragged, .right)
        case .middle: return (.otherMouseDown, .otherMouseUp, .otherMouseDragged, .center)
        }
    }

    func currentPoint(_ target: PostTarget) -> CGPoint {
        if let p = lastPoint[target] { return p }
        return CGEvent(source: nil)?.location ?? .zero
    }

    private var downStrokes: [String: KeyStroke] = [:]

    public func post(_ e: OSEvent, to target: PostTarget) throws {
        try post(e, to: target, validating: {})
    }

    public func post(_ e: OSEvent, to target: PostTarget, validating: () throws -> Void) throws {
        func point() -> CGPoint {
            if let x = e.x, let y = e.y { return CGPoint(x: x, y: y) }
            return currentPoint(target)
        }
        switch e.kind {
        case .sleep:
            var remaining = e.ms
            while remaining > 0 {
                try validating()
                let slice = min(remaining, 8)
                usleep(useconds_t(slice) * 1000)
                remaining -= slice
            }
        case .mouseMove, .mouseDown, .mouseUp, .mouseDrag:
            let point = point()
            if case .process = target, e.kind == .mouseDown, !Self.canPost { throw PostError.noPostAccess }
            let t = mouseTypes(e.button)
            let type: CGEventType
            switch e.kind {
            case .mouseMove: type = .mouseMoved
            case .mouseDown: type = t.down
            case .mouseUp: type = t.up
            default: type = t.drag
            }
            guard let ev = CGEvent(mouseEventSource: source, mouseType: type, mouseCursorPosition: point, mouseButton: t.cg) else {
                throw PostError.createFailed(e.kind.rawValue)
            }
            if e.kind == .mouseDown || e.kind == .mouseUp {
                ev.setIntegerValueField(.mouseEventClickState, value: Int64(e.clickState))
            }
            let destination = try destination(e.kind, at: point, target: target)
            if let destination { try Self.route(ev, point: point, window: destination) }
            tag(ev, flags: e.flags)
            try validating()
            deliver(ev, target)
            didPost(e.kind, at: point, to: target, window: destination)
        case .keyDown, .keyUp:
            // Character keys follow the user's layout (AZERTY code 0 is "q").
            guard let key = e.key, let stroke = downStrokes[key] ?? KeyboardLayout.shared.resolveStroke(key),
                let ev = CGEvent(keyboardEventSource: source, virtualKey: CGKeyCode(stroke.code), keyDown: e.kind == .keyDown)
            else { throw PostError.createFailed(e.kind.rawValue) }
            tag(ev, flags: e.flags | stroke.flags)
            try validating()
            deliver(ev, target)
            downStrokes[key] = e.kind == .keyDown ? stroke : nil
        case .unicode:
            let units = Array((e.text ?? "").utf16)
            // Prepare the matching up before posting the down so neither a
            // creation failure nor cancellation can strand a Unicode key.
            let pair = try [true, false].map { down -> CGEvent in
                guard let ev = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: down) else {
                    throw PostError.createFailed("unicode")
                }
                units.withUnsafeBufferPointer { ev.keyboardSetUnicodeString(stringLength: units.count, unicodeString: $0.baseAddress) }
                tag(ev, flags: e.flags)
                return ev
            }
            try validating()
            for ev in pair { deliver(ev, target) }
        case .scroll:
            guard let ev = CGEvent(scrollWheelEvent2Source: source, units: .line, wheelCount: 2, wheel1: Int32(e.dy), wheel2: Int32(e.dx), wheel3: 0) else {
                throw PostError.createFailed("scroll")
            }
            ev.location = point()
            tag(ev, flags: e.flags)
            try validating()
            deliver(ev, target)
        }
    }
}
