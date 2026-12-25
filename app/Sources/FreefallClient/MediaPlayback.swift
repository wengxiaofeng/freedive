import ApplicationServices
import Foundation
import FreefallCore
import ScriptingBridge

/// Bound to a single process and document window on the serial input queue.
/// The current action on a live transport control is evidence of playback state.
final class MediaPlayback {
    enum State { case paused, playing }

    private let process: ProcessIdentity
    private let target: Target
    private let player: ScriptedPlayer?

    init?(pid: pid_t) {
        guard !Thread.isMainThread, pid > 0, pid != getpid(),
              let process = ProcessIdentity.of(pid),
              let target = Probe(pid: pid).target(), ProcessIdentity.of(pid) == process else { return nil }
        switch Probe(pid: pid).menuControl() {
        case .found: player = nil
        case .ambiguous: return nil
        case .absent:
            guard let transport = ScriptedPlayer(pid: pid, target: target) else { return nil }
            player = transport
        }
        self.process = process
        self.target = target
        guard current() else { return nil }
    }

    private var sameProcess: Bool { ProcessIdentity.of(process.pid) == process }

    func current() -> Bool {
        sameProcess && Probe(pid: process.pid).target() == target && sameProcess
    }

    private func control() -> Control? {
        guard current() else { return nil }
        let control: Control?
        if let player {
            control = player.control()
        } else {
            guard case let .found(item) = Probe(pid: process.pid).menuControl() else { return nil }
            control = item
        }
        return current() ? control : nil
    }

    func state() -> State? { control()?.state }

    func setPlaying(_ playing: Bool, allowed: () -> Bool) -> Bool {
        Self.transition(to: playing ? .playing : .paused, read: control, allowed: { allowed() && sameProcess })
    }

    /// The app can consume an event even if the RPC fails. Poll the result
    /// briefly and never issue the same press twice or try another transport.
    static func transition(to desired: State, read: () -> Control?, allowed: () -> Bool,
                           delay: () -> Void = { Thread.sleep(forTimeInterval: 0.012) }) -> Bool {
        guard allowed(), let initial = read(), allowed() else { return false }
        if initial.state == desired { return true }
        guard initial.recheck(), allowed() else { return false }
        initial.press()
        let deadline = ProcessInfo.processInfo.systemUptime + 0.35
        for attempt in 0..<12 {
            if attempt > 0 { delay() }
            guard allowed(), ProcessInfo.processInfo.systemUptime < deadline,
                  let result = read(), allowed() else { return false }
            if result.state == desired { return true }
        }
        return false
    }

    struct Target: Equatable {
        let window: AXUIElement
        let document: String?
    }

    struct Control {
        let state: State
        let recheck: () -> Bool
        let press: () -> Void
    }

    enum MenuControl { case found(Control), absent, ambiguous }

    struct Probe {
        let app: AXUIElement
        let read: (AXUIElement, [String]) -> [AnyObject]?
        let pressable: (AXUIElement) -> Bool
        let press: (AXUIElement) -> Void

        private static let overlays: Set<String> = ["AXSheet", "AXDialog", "AXPopover", "AXMenu", "AXMenuItem"]

        func target() -> Target? {
            guard let attrs = read(app, [kAXWindowsAttribute, kAXMainWindowAttribute, kAXFocusedWindowAttribute,
                                         kAXFocusedUIElementAttribute]),
                  let windows = attrs[0] as? [AXUIElement], windows.count == 1, let window = windows.first,
                  CFEqual(attrs[1], window), CFEqual(attrs[2], window),
                  CFGetTypeID(attrs[3]) == AXUIElementGetTypeID(),
                  let field = read(attrs[3] as! AXUIElement, [kAXRoleAttribute, kAXSubroleAttribute]),
                  let role = field[0] as? String, !Self.overlays.contains(role),
                  !ElementContext.isSecure(role: role, subrole: field[1] as? String ?? ""),
                  let win = read(window, [kAXRoleAttribute, kAXSubroleAttribute, kAXModalAttribute, kAXMinimizedAttribute,
                                          kAXChildrenAttribute, "AXSheets", kAXDocumentAttribute]),
                  win[0] as? String == "AXWindow", win[1] as? String == "AXStandardWindow",
                  win[2] as? Bool == false, win[3] as? Bool == false,
                  let children = win[4] as? [AXUIElement], children.count <= 64,
                  (win[5] as? [AXUIElement] ?? []).isEmpty else { return nil }
            for child in children {
                guard let role = read(child, [kAXRoleAttribute])?.first as? String,
                      !Self.overlays.contains(role) else { return nil }
            }
            return Target(window: window, document: win[6] as? String)
        }

        static func state(for label: String) -> State? {
            switch label.lowercased() {
            case "play", "播放": return .paused
            case "pause", "暂停", "暫停": return .playing
            default: return nil
            }
        }

        // Restrict discovery to playback commands in the app's menu bar.
        // Never search document content, history or recent-file submenus.
        private static let headings: Set<String> = [
            "playback", "player", "controls", "control", "transport", "audio", "video", "movie",
            "播放", "播放器", "播放控制", "控制", "控制项", "控制項", "视频", "影片", "音频", "音訊",
        ]
        private static let itemKeys = [kAXRoleAttribute, kAXTitleAttribute, kAXEnabledAttribute, kAXChildrenAttribute]

        func menuControl() -> MenuControl {
            guard let bar = read(app, [kAXMenuBarAttribute])?.first,
                  CFGetTypeID(bar) == AXUIElementGetTypeID(),
                  let headers = read(bar as! AXUIElement, [kAXChildrenAttribute])?.first as? [AXUIElement],
                  headers.count <= 32 else { return .ambiguous }
            var result: MenuControl = .absent
            for header in headers {
                guard let name = read(header, [kAXTitleAttribute])?.first as? String else { return .ambiguous }
                guard Self.headings.contains(name.lowercased()) else { continue }
                guard let heading = read(header, [kAXEnabledAttribute, kAXChildrenAttribute]),
                      heading[0] as? Bool == true, let menus = heading[1] as? [AXUIElement], menus.count == 1,
                      let items = read(menus[0], [kAXChildrenAttribute])?.first as? [AXUIElement],
                      items.count <= 128 else { return .ambiguous }
                for item in items {
                    guard let attrs = read(item, Self.itemKeys) else { return .ambiguous }
                    guard let title = attrs[1] as? String, let state = Self.state(for: title) else { continue }
                    guard case .absent = result, attrs[0] as? String == "AXMenuItem",
                          attrs[2] as? Bool == true, (attrs[3] as? [AXUIElement] ?? []).isEmpty,
                          pressable(item) else { return .ambiguous }
                    result = .found(Control(state: state, recheck: {
                        guard let values = read(item, Self.itemKeys) else { return false }
                        return values[0] as? String == "AXMenuItem" && values[1] as? String == title &&
                            values[2] as? Bool == true && (values[3] as? [AXUIElement] ?? []).isEmpty
                    }, press: { press(item) }))
                }
            }
            return result
        }
    }
}

extension MediaPlayback.Probe {
    init(pid: pid_t) {
        let reader = AXAttributeReader(pid: pid, purpose: .inputValidation)
        self.init(app: AXUIElementCreateApplication(pid), read: reader.read,
                  pressable: { AXNode($0).actions.contains(kAXPressAction) },
                  press: { _ = AXNode($0).perform(kAXPressAction) })
    }
}

// ScriptingBridge generates the concrete selectors from the running
// application's scripting dictionary. Neither scripts nor selector names
// can be supplied by a model. This is only for a sole, file-backed document.
@objc private protocol PlayerApplication {
    @objc optional func documents() -> SBElementArray
}
extension SBApplication: PlayerApplication {}

@objc private protocol PlayerDocument {
    @objc optional var file: NSURL { get }
    @objc optional var playing: Bool { get }
    @objc optional func play()
    @objc optional func pause()
}
extension SBObject: PlayerDocument {}

private struct ScriptedPlayer {
    let app: SBApplication
    let file: URL

    init?(pid: pid_t, target: MediaPlayback.Target) {
        guard let app = SBApplication(processIdentifier: pid), app.isRunning,
              app.responds(to: #selector(PlayerApplication.documents)) else { return nil }
        app.timeout = 12 // Apple event timeouts are measured in sixtieths of a second.
        app.sendMode = AESendMode(kAEWaitReply | kAENeverInteract)
        guard let (_, file) = Self.document(app) else { return nil }
        if let location = target.document, let url = URL(string: location), url.isFileURL,
           url.standardizedFileURL != file { return nil }
        self.app = app
        self.file = file
    }

    private static func document(_ app: SBApplication) -> (SBObject, URL)? {
        // ScriptingBridge resolves commands on document proxies at runtime.
        // Its scripting class can report no instance methods even for a player.
        guard app.isRunning, let docs = (app as PlayerApplication).documents?(), docs.count == 1,
              app.lastError() == nil, let doc = docs.firstObject as? SBObject,
              doc.responds(to: #selector(PlayerDocument.play)),
              doc.responds(to: #selector(PlayerDocument.pause)),
              doc.responds(to: #selector(getter: PlayerDocument.playing)),
              doc.responds(to: #selector(getter: PlayerDocument.file)),
              let file = (doc as PlayerDocument).file, file.isFileURL, doc.lastError() == nil else { return nil }
        return (doc, (file as URL).standardizedFileURL)
    }

    private func snapshot() -> (SBObject, MediaPlayback.State)? {
        guard let (doc, location) = Self.document(app), location == file,
              let playing = (doc as PlayerDocument).playing, doc.lastError() == nil else { return nil }
        return (doc, playing ? .playing : .paused)
    }

    func control() -> MediaPlayback.Control? {
        guard let (doc, state) = snapshot() else { return nil }
        return MediaPlayback.Control(state: state, recheck: { snapshot()?.1 == state }, press: {
            let movie = doc as PlayerDocument
            if state == .paused { movie.play?() } else { movie.pause?() }
        })
    }
}
