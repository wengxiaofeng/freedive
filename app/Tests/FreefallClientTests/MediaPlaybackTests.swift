import ApplicationServices
import Foundation
import Testing
@testable import FreefallClient

@Suite struct MediaPlaybackTests {
    /// AX objects are opaque tokens. The tests issue neither Apple events nor AX queries.
    private final class Player {
        let app = AXUIElementCreateApplication(400001)
        var window = AXUIElementCreateApplication(400002)
        let focus = AXUIElementCreateApplication(400003)
        let bar = AXUIElementCreateApplication(400004)
        let heading = AXUIElementCreateApplication(400005)
        let menu = AXUIElementCreateApplication(400006)
        let button = AXUIElementCreateApplication(400007)
        let other = AXUIElementCreateApplication(400008)
        var title = "播放"
        var header = "Playback"
        var document = "file:///fixture.mp4"
        var secondWindow = false, movedFocus = false, modal = false, sheet = false, secure = false
        var duplicate = false, enabled = true, pressable = true, submenu = false, ignored = false
        var presses = 0

        var probe: MediaPlayback.Probe {
            MediaPlayback.Probe(app: app, read: read, pressable: { self.pressable && $0 == self.button },
                                press: { _ in
                                    self.presses += 1
                                    if !self.ignored { self.title = self.title == "播放" ? "暂停" : "播放" }
                                })
        }

        func read(_ node: AXUIElement, _ names: [String]) -> [AnyObject]? {
            let values: [String: Any]
            switch node {
            case app:
                values = ["AXWindows": secondWindow ? [window, other] : [window], "AXMainWindow": window,
                          "AXFocusedWindow": movedFocus ? other : window, "AXFocusedUIElement": focus, "AXMenuBar": bar]
            case window:
                values = ["AXRole": "AXWindow", "AXSubrole": "AXStandardWindow", "AXModal": modal,
                          "AXMinimized": false, "AXChildren": sheet ? [focus, other] : [focus],
                          "AXSheets": [AXUIElement](), "AXDocument": document]
            case focus: values = ["AXRole": "AXTextField", "AXSubrole": secure ? "AXSecureTextField" : "AXStandardTextField"]
            case other: values = ["AXRole": "AXSheet"]
            case bar: values = ["AXChildren": [heading]]
            case heading: values = ["AXTitle": header, "AXEnabled": true, "AXChildren": [menu]]
            case menu: values = ["AXChildren": duplicate ? [button, button] : [button]]
            case button:
                values = ["AXRole": "AXMenuItem", "AXTitle": title, "AXEnabled": enabled,
                          "AXChildren": submenu ? [other] : []]
            default: return nil
            }
            return names.map { (values[$0] ?? NSNull()) as AnyObject }
        }

        func control() -> MediaPlayback.Control? {
            guard case let .found(item) = probe.menuControl() else { return nil }
            return item
        }

        func request(_ desired: MediaPlayback.State) -> Bool {
            MediaPlayback.transition(to: desired, read: control, allowed: { true }, delay: {})
        }
    }

    @Test func requiresUnambiguousWindowAndStableDocument() throws {
        let player = Player()
        let target = try #require(player.probe.target())
        player.document = "file:///changed.mp4"
        #expect(player.probe.target() != target)
        player.document = "file:///fixture.mp4"
        #expect(player.probe.target() == target)
        player.window = AXUIElementCreateApplication(400009)
        #expect(player.probe.target() != target)
        for key in [\Player.secondWindow, \.movedFocus, \.modal, \.sheet, \.secure] {
            let test = Player()
            test[keyPath: key] = true
            #expect(test.probe.target() == nil)
        }
    }

    @Test func onlyAllowsAnExactUniqueEnabledLeafAction() {
        let player = Player()
        for name in ["Play", "Pause", "播放", "暂停", "暫停"] {
            player.title = name
            #expect(player.control() != nil)
        }
        for name in ["Play All", "Play/Pause", "Pause Recording", "播放…", "全部播放", "play.mov"] {
            player.title = name
            #expect(player.control() == nil)
        }
        player.title = "Play"
        player.header = "History"
        #expect(player.control() == nil)
        for key in [\Player.duplicate, \.pressable, \.enabled, \.submenu] {
            let test = Player()
            test[keyPath: key].toggle()
            guard case .ambiguous = test.probe.menuControl() else { Issue.record("Unsafe action"); continue }
        }
    }

    @Test func verifiesStateInsteadOfTogglingOrRetrying() {
        let player = Player()
        #expect(player.request(.paused))
        #expect(player.presses == 0)
        #expect(player.request(.playing))
        #expect(player.request(.playing))
        #expect(player.presses == 1)
        #expect(player.request(.paused))
        #expect(player.presses == 2)
        player.ignored = true
        #expect(!player.request(.playing))
        #expect(player.presses == 3)
    }

    @Test func changedCommandOrCancelledScopeCannotFire() throws {
        let player = Player()
        let old = try #require(player.control())
        player.title = "Pause"
        #expect(!MediaPlayback.transition(to: .playing, read: { old }, allowed: { true }))
        var allowed = true
        #expect(!MediaPlayback.transition(to: .paused, read: {
            defer { allowed = false }
            return player.control()
        }, allowed: { allowed }))
        #expect(player.presses == 0)
    }
}
