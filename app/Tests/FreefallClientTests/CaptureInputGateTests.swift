import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// No ScreenCaptureKit stream, real application launch or UI input.
@MainActor @Suite struct CaptureInputGateTests {
    private let app = ProcessIdentity(pid: 1_000_001, startSec: 7, startUsec: 0)

    private func frame(_ seq: UInt32, captured: Double?) -> CapturedFrame {
        let display = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1280, heightPt: 800, scale: 1)
        return CapturedFrame(jpeg: Data(), seq: seq, ts: captured ?? 10, width: 1280, height: 800,
                             display: display, changedRect: [], captured: captured)
    }

    private func session() -> (ClientSession, ScreenCapturer) {
        var config = SessionConfig()
        config.ownerToken = "test"
        config.captureMode = .screen
        let s = ClientSession(config: config)
        s.brainVerified = true
        let c = s.newCapturer()
        s.capturer = c
        let first = frame(1, captured: 0)
        #expect(c.inputGate.accept(first))
        s.recordFrame(first)
        s.handle(Envelope(type: EventType.taskUpdated, ts: 0, data: ["state": "active", "task_id": "1"]))
        s.executor.targetAlive = { [app] in $0 == app }
        s.executor.resolveOpen = { _ in .app(path: "/Mock.app") }
        s.executor.performOpen = { _, _ in nil }
        s.executor.runningPID = { _ in nil }
        return (s, c)
    }

    private func eventually(_ done: () -> Bool) async throws {
        for _ in 0..<150 {
            if done() { return }
            try await Task.sleep(nanoseconds: 5_000_000)
        }
        try #require(done())
    }

    @Test func privacyRevokesBeforeUIHoldAndRequiresNewPixels() {
        let (s, c) = session()
        defer { s.close() }
        c.secureFields = { _ in .hold(.noAccess) }
        #expect(c.maskFields(.screen(front: nil)) == nil)
        #expect(s.framesHeld == nil && !c.inputGate.allows(1))
        c.secureFields = { _ in .mask([]) }
        #expect(c.maskFields(.screen(front: nil)) != nil)
        #expect(!c.inputGate.accept(frame(2, captured: 0)))
        #expect(!c.inputGate.accept(frame(3, captured: nil)))
        #expect(c.inputGate.accept(frame(4, captured: s.clock.now() + 0.01)))
        #expect(!c.inputGate.allows(1) && c.inputGate.allows(4))
        #expect(!c.inputGate.allows(5) && !c.inputGate.accept(frame(3, captured: 20)))
        c.streamStopped(NSError(domain: "test", code: 1))
        #expect(!c.inputGate.allows(4))
        #expect(!c.inputGate.accept(frame(5, captured: 20)))
    }

    @Test func queuedOpenCannotOutliveLockEvenAfterNewFrame() async throws {
        let (s, c) = session()
        defer { s.close() }
        var received: ExecOutcome?
        s.events.commandDone = { _, out in received = out }
        s.executor.performOpen = { _, _ in
            Issue.record("A queued launch survived the lock")
            return nil
        }
        s.work.suspend()
        s.queue = [WireCommand(cmdID: "open", line: #"open "Example""#, frameSeq: 1, mode: "background")]
        s.pump()
        s.screensAsleep = true
        #expect(!c.inputGate.allows(1))
        s.screensWoke()
        #expect(!c.inputGate.allows(1))
        #expect(c.inputGate.accept(frame(2, captured: s.clock.now() + 0.01)))
        s.work.resume()
        try await eventually { received != nil }
        #expect(received?.error == "stale_target")
    }

    @Test func wakingTheMonitorDoesNotUnlockTheSession() {
        let (s, c) = session()
        defer { s.close() }
        s.screenState(locked: true)
        s.screenState(displaySleeping: true)
        s.screenState(displaySleeping: false)
        #expect(s.screensAsleep && !c.inputGate.allows(1))
        let lockedFrame = frame(2, captured: s.clock.now())
        s.screenState(locked: false)
        #expect(!s.screensAsleep && !c.inputGate.accept(lockedFrame))
        #expect(c.inputGate.accept(frame(3, captured: s.clock.now() + 0.01)))
        #expect(c.inputGate.allows(3) && !c.inputGate.allows(1))
    }

    @Test func browserResolutionCannotOutliveAStreamStop() async throws {
        let (s, c) = session()
        defer { s.close() }
        let started = DispatchSemaphore(value: 0), resume = DispatchSemaphore(value: 0)
        var received: ExecOutcome?
        s.events.commandDone = { _, out in received = out }
        s.browserNavigation.resolveBrowser = { _, _ in
            started.signal()
            _ = resume.wait(timeout: .now() + 2)
            return URL(fileURLWithPath: "/Mock.app")
        }
        s.executor.performOpen = { _, _ in
            Issue.record("A browser launched without active capture")
            return nil
        }
        var cmd = WireCommand(cmdID: "browser", line: #"open "浏览器""#, frameSeq: 1, mode: "background")
        cmd.browser = .init(name: .default)
        s.queue = [cmd]
        s.pump()
        try await eventually { started.wait(timeout: .now()) == .success }
        c.streamStopped(NSError(domain: "test", code: 1))
        resume.signal()
        try await eventually { received != nil }
        #expect(received?.error == "browser_unavailable" && s.executor.lastPID == nil)
    }

    @Test func browserMustNotBorrowALocalFrameWhenTheWireOmitsIt() {
        let (s, _) = session()
        defer { s.close() }
        s.lastFrameSeq = 1
        var received: ExecOutcome?
        s.events.commandDone = { _, out in received = out }
        s.browserNavigation.resolveBrowser = { _, _ in
            Issue.record("Missing frame reached browser resolution")
            return nil
        }
        s.handle(Envelope(type: EventType.commands, ts: 0, data: [
            "cmds": [["cmd_id": "browser", "line": "open \"浏览器\"", "mode": "background",
                      "browser": ["name": "default"]]],
        ]))
        #expect(received?.error == "browser_unavailable")
    }

    private func lookup(_ s: ClientSession, selected: Bool) async throws {
        let node = AXNode.application(pid: app.pid)
        let item = AXElementInfo(role: "AXTab", label: "字节圈", value: selected ? "1" : "0",
                                 x: 8, y: 340, w: 64, h: 54)
        s.lookupTab = { [app] _, mapping, _, _ in
            .match(.init(process: app, window: node, windowID: 10, node: node,
                         rect: CGRect(x: 8, y: 340, width: 64, height: 54), element: item, mapping: mapping))
        }
        var count: Int?
        s.events.axQuery = { _, n, _ in count = n }
        s.answerAX(AXQuery(queryID: "lookup", tabLabel: "字节圈", frameSeq: 1))
        try await eventually { count != nil }
        #expect(count == 1)
    }

    @Test(arguments: [true, false]) func targetCommittedBeforeSuccess(selected: Bool) async throws {
        let (s, _) = session()
        defer { s.close() }
        let ex = s.executor
        #expect(ex.execute(.open(target: "Previous"), mapping: nil).ok)
        #expect(ex.launchingPath != nil)
        try await lookup(s, selected: selected)
        if !selected {
            #expect(ex.lastPID == nil && ex.launchingPath != nil)
            var received: ExecOutcome?
            s.events.commandDone = { _, out in received = out }
            s.pressTab = { _, _, allowed in ExecOutcome(ok: allowed(), via: "ax-tab") }
            s.queue = [WireCommand(cmdID: "press", line: "click 40 367", frameSeq: 1, mode: "background", tabQueryID: "lookup")]
            s.pump()
            try await eventually { received != nil }
            #expect(received?.ok == true)
        }
        #expect(ex.launchingPath == nil && ex.targetPID(at: nil) == app.pid)
        #expect(ex.postedCount == 0)
    }

    @Test(arguments: ["sleep", "stop", "privacy"]) func revokedTabNeverPresses(reason: String) async throws {
        let (s, c) = session()
        defer { s.close() }
        try await lookup(s, selected: false)
        var received: ExecOutcome?
        s.events.commandDone = { _, out in received = out }
        s.pressTab = { _, _, allowed in
            NativeTabs.verify(allowed: allowed, selected: { false }, press: {
                Issue.record("An interrupted tab was pressed")
            }, pause: {})
        }
        s.work.suspend()
        s.queue = [WireCommand(cmdID: "press", line: "click 40 367", frameSeq: 1, mode: "background", tabQueryID: "lookup")]
        s.pump()
        switch reason {
        case "sleep": s.screensAsleep = true
        case "stop": s.captureStopped(c)
        default:
            c.secureFields = { _ in .hold(.noAccess) }
            _ = c.maskFields(.screen(front: nil))
        }
        s.work.resume()
        try await eventually { received != nil }
        #expect(received?.error == "stale_target" && s.executor.lastPID == nil)
    }
}
