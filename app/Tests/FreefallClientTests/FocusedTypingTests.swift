import Testing
import FreefallCore
@testable import FreefallClient

@Suite struct FocusedTypingTests {
    @Test func inputAfterFocusOnlyUsesTheOriginalField() {
        for change in ["same", "gap", "moved", "lostAgain", "restarted", "revoked"] {
            let poster = RecordingPoster()
            let ex = Executor(mode: .background, poster: poster)
            let p = ProcessIdentity(pid: 200101, startSec: 5, startUsec: 1)
            ex.boundTarget = { p }
            ex.targetAlive = { $0 == p }
            ex.typesIntoSecureField = { false }
            ex.preferAX = false
            #expect(ex.followTab(p, allowed: { true }))
            var expected = p
            if change == "restarted" { expected.startSec += 1 }
            var focused = change == "same"
            var allowed = true
            var attempts = 0
            ex.pendingText = .init(process: expected, current: { focused }, restore: { _ in
                attempts += 1
                if change == "revoked" { allowed = false }
                focused = change == "gap"
                return change != "moved"
            })
            let out = ex.guardedInput(allowed: { allowed }) {
                ex.execute(.type(text: "sample"), mapping: nil)
            }
            let success = ["same", "gap"].contains(change)
            #expect(out.ok == success)
            #expect(attempts == (["same", "restarted"].contains(change) ? 0 : 1))
            #expect(poster.log.isEmpty != success)
            #expect(ex.pendingText == nil)
        }
    }

    @Test func selectionAndTypingCannotFollowTheWrongControl() {
        let poster = RecordingPoster()
        let ex = Executor(mode: .background, poster: poster)
        let p = ProcessIdentity(pid: 200102, startSec: 6, startUsec: 1)
        ex.boundTarget = { p }
        ex.targetAlive = { $0 == p }
        ex.typesIntoSecureField = { false }
        ex.preferAX = false
        #expect(ex.followTab(p, allowed: { true }))
        ex.pendingText = .init(process: p, current: { false }, restore: { _ in false })
        #expect(ex.execute(.press(keys: ["cmd","a"]), mapping: nil).error == "stale_target")
        #expect(poster.log.isEmpty)
        ex.pendingText = .init(process: p, current: { false }, restore: { _ in false })
        ex.releaseAll()
        #expect(ex.pendingText == nil)
    }

    @Test func wrongFieldAfterFocusOrClickReceivesNoText() {
        for focused in [false, true] {
            let poster = RecordingPoster()
            let ex = Executor(mode: .background, poster: poster)
            var attempts = 0
            let out = ex.typeIntoElement("example", pid: 42, mapping: nil, focus: { focused },
                                         stillFocused: { false }, axInsert: { attempts += 1; return nil },
                                         clickCenter: { ExecOutcome(ok: true, via: "test") })
            #expect(!out.ok && out.error == "stale_target")
            #expect(attempts == 0 && poster.log.isEmpty)
        }
    }

    @Test func focusLossAfterAXPreventsKeyboardFallbackAndDoesNotLeakIntoNextCommand() {
        let poster = RecordingPoster()
        let ex = Executor(mode: .drive, poster: poster)
        ex.frontmostPID = { 42 }
        ex.typesIntoSecureField = { false }
        var valid = true
        let out = ex.typeIntoElement("example", pid: 42, mapping: nil, focus: { true },
                                     stillFocused: { valid }, axInsert: { valid = false; return nil },
                                     clickCenter: { Issue.record("unexpected click"); return .init(ok: false, via: "test") })
        #expect(!out.ok && out.error == "stale_target")
        #expect(poster.log.isEmpty)
        #expect(ex.execute(.type(text: "other"), mapping: nil).ok)
        #expect(!poster.log.isEmpty)
    }

    @Test func focusLossPreventsWholeValueReplacement() {
        let ex = Executor(mode: .background, poster: RecordingPoster())
        var writes = 0
        let field = Executor.AXTextField(readValue: { "" }, isSettable: { _ in true },
                                         set: { _, _ in writes += 1; return false })
        let out = ex.axType("example", field: field, planned: [], stillFocused: { writes == 0 })
        #expect(out?.error == "stale_target")
        #expect(writes == 1)
    }

    @Test func releaseClearsRememberedFieldWithNoHeldKeys() {
        let ex = Executor(mode: .background, poster: RecordingPoster())
        ex.lastFocused = AXNode.application(pid: 42)
        ex.releaseAll()
        #expect(ex.lastFocused == nil)
    }
}
