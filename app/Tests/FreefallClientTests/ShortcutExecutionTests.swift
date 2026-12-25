import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Use an unreachable PID and a recording poster for both input routes.
@Suite struct ShortcutExecutionTests {
    private let pid = pid_t.max
    private let go = Command.press(keys: ["cmd", "shift", "g"])

    private func fixture(_ mode: InputMode, shared: Bool = true) -> (Executor, RecordingPoster) {
        let poster = RecordingPoster()
        let e = Executor(mode: mode, targetApp: shared ? "FixtureApp" : nil, poster: poster)
        e.frontmostPID = { [pid] in pid }
        e.frontmostWait = 0
        e.bringForward = { _ in Issue.record("No real activation") }
        e.typesIntoSecureField = { false }
        if shared {
            e.boundTarget = { [pid] in ProcessIdentity(pid: pid, startSec: 1, startUsec: 0) }
            e.targetAlive = { _ in true }
        }
        return (e, poster)
    }

    @Test(arguments: [InputMode.background, .drive])
    func checksTheRecipientAndIntentBeforeEachUse(_ mode: InputMode) {
        let (e, poster) = fixture(mode)
        // Background's keyboard recipient can differ from the frontmost app.
        if mode == .background { e.frontmostPID = { 999 } }
        var checks = 0
        e.shortcutMatches = { target, keys, title in
            #expect(poster.log.isEmpty)
            #expect(target == pid && keys == ["cmd", "shift", "g"] && title == "前往文件夹")
            checks += 1
            return checks == 1  // The next window no longer has this binding.
        }
        func run() -> ExecOutcome {
            e.execute(go, mapping: nil, confirmed: false, browser: nil, shortcutTitle: "前往文件夹")
        }
        #expect(run().ok)
        #expect(poster.log.compactMap { $0.0.key } == ["cmd", "shift", "g", "g", "shift", "cmd"])
        #expect(poster.log.allSatisfy { $0.1 == .process(pid) })
        poster.clear()
        let refused = run()
        #expect(checks == 2)
        #expect(!refused.ok && refused.error == "shortcut_unavailable")
        #expect(refused.via == "none" && refused.postedAt == nil)
        #expect(poster.log.isEmpty && e.held.isEmpty)
    }

    @Test(arguments: [false, true])
    func driveRechecksTheFrontmostProcessAfterLookup(shared: Bool) {
        let (e, poster) = fixture(.drive, shared: shared)
        var front = pid
        e.frontmostPID = { front }
        e.shortcutMatches = { target, _, _ in
            #expect(target == front)
            front = 999
            return true
        }
        let refused = e.execute(go, mapping: nil, confirmed: false, browser: nil, shortcutTitle: "Go to Folder")
        #expect(front == 999 && !refused.ok)
        #expect(poster.log.isEmpty && e.postedCount == 0)
    }

    @Test(arguments: [InputMode.background, .drive])
    func heldModifiersParticipateInTheLookup(_ mode: InputMode) {
        let (e, poster) = fixture(mode)
        #expect(e.execute(.hold(key: "shift"), mapping: nil).ok)
        poster.clear()
        var checked: [String] = []
        e.shortcutMatches = { _, keys, _ in
            checked = keys
            return false
        }
        let refused = e.execute(.press(keys: ["cmd", "s"]), mapping: nil, confirmed: false, browser: nil,
                                shortcutTitle: "保存")
        #expect(checked == ["shift", "cmd", "s"])
        #expect(!refused.ok && refused.error == "shortcut_unavailable")
        e.releaseAll()
        #expect(poster.log.map(\.0.kind) == [.keyUp])
        #expect(poster.log.first?.0.key == "shift")
    }

    @Test(arguments: [InputMode.background, .drive])
    func aTitleCannotOverrideSystemRefusalsAndRawKeysRetainTheirBehavior(_ mode: InputMode) {
        let (e, poster) = fixture(mode)
        e.shortcutMatches = { _, _, _ in
            Issue.record("Neither prohibited chords nor raw direct input should consult the menu")
            return true
        }
        let refused = e.execute(.press(keys: ["cmd", "shift", "q"]), mapping: nil, confirmed: true,
                                browser: nil, shortcutTitle: "Quit")
        #expect(refused.error == Executor.sessionChordRefused && poster.log.isEmpty)
        #expect(e.execute(.press(keys: ["cmd", "f"]), mapping: nil).ok)
        #expect(poster.log.compactMap { $0.0.key } == ["cmd", "f", "f", "cmd"])
    }
}
