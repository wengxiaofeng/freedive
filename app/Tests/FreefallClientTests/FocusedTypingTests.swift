import Testing
import FreefallCore
@testable import FreefallClient

@Suite struct FocusedTypingTests {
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
