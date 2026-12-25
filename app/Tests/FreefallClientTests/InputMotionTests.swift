import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Each input endpoint is a recorder, even for the Drive path.
@Suite struct InputMotionTests {
    private final class InterruptPoster: EventPoster {
        var log: [OSEvent] = []
        var onPost: (OSEvent) -> Void = { _ in }
        func post(_ event: OSEvent, to target: PostTarget) {
            log.append(event)
            onPost(event)
        }
    }

    private static let display = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1280, heightPt: 800, scale: 1)
    private let mapping = Mapping(shotW: 1280, shotH: 800, display: Self.display)

    @Test func shortcutFallbackPrefersMainKeyboardKeysAndPreservesTheCurrentLayout() {
        var layout = [".": KeyStroke(code: 65), "a": KeyStroke(code: 12), "/": KeyStroke(code: 26, flags: 1)]
        KeyboardLayout.mergeASCII([".": KeyStroke(code: 47), "a": KeyStroke(code: 0), "/": KeyStroke(code: 44)], into: &layout)
        #expect(layout["."]?.code == 47)
        #expect(layout["a"]?.code == 12)
        #expect(layout["/"] == KeyStroke(code: 26, flags: 1))
    }

    @Test func cancellationDuringDragReleasesAtOriginWithoutFinishingThePath() {
        let poster = InterruptPoster()
        let ex = Executor(mode: .drive, poster: poster)
        var allowed = true
        poster.onPost = { if $0.kind == .mouseDown { allowed = false } }
        let out = ex.guardedInput(allowed: { allowed }) {
            ex.execute(.drag(x1: 20, y1: 30, x2: 600, y2: 440), mapping: mapping)
        }
        #expect(!out.ok && out.error == "stale_target" && ex.held.isEmpty)
        #expect(poster.log.map(\.kind) == [.mouseMove, .mouseDown, .mouseDrag, .mouseUp])
        #expect(poster.log.allSatisfy { $0.x == 20.5 && $0.y == 30.5 })
        #expect(ex.releaseAll().isEmpty)
    }

    @Test func cancellationBetweenChunksOrChordEventsDoesNotPostRemainingInput() {
        let poster = InterruptPoster()
        let ex = Executor(mode: .drive, poster: poster)
        ex.typesIntoSecureField = { false }
        let long = String(repeating: "字", count: 45)
        let first = ex.guardedInput(allowed: { poster.log.isEmpty }) {
            ex.execute(.type(text: long), mapping: nil)
        }
        #expect(!first.ok && poster.log.count == 1 && poster.log.first?.text?.count == 20)
        poster.log.removeAll()
        let chord = ex.guardedInput(allowed: { poster.log.isEmpty }) {
            ex.execute(.press(keys: ["cmd", "a"]), mapping: nil)
        }
        #expect(!chord.ok && ex.held.isEmpty && poster.log.map(\.kind) == [.keyDown, .keyUp])
        #expect(poster.log.map(\.key) == ["cmd", "cmd"])
        #expect(ex.execute(.press(keys: ["a"]), mapping: nil).ok)
    }

    @Test func targetChangesDuringPreparationAreCheckedAtThePressItself() {
        let poster = InterruptPoster()
        let ex = Executor(mode: .drive, poster: poster)
        let out = ex.guardedInput(allowed: { true }, target: { poster.log.isEmpty }) {
            ex.execute(.click(x: 40, y: 30, button: .left, count: 1), mapping: mapping)
        }
        #expect(!out.ok && out.error == "stale_target")
        #expect(poster.log.map(\.kind) == [.mouseMove])
    }

    @Test func cancellationDuringNativeEventPreparationPreventsDelivery() {
        final class PreparingPoster: EventPoster {
            var allowed = true
            var sent: [OSEvent.Kind] = []
            func post(_ e: OSEvent, to target: PostTarget) { sent.append(e.kind) }
            func post(_ e: OSEvent, to target: PostTarget, validating: () throws -> Void) throws {
                if e.kind == .mouseDown { allowed = false }
                try validating()
                post(e, to: target)
            }
        }
        let poster = PreparingPoster()
        let ex = Executor(mode: .drive, poster: poster)
        let out = ex.guardedInput(allowed: { poster.allowed }) {
            ex.execute(.click(x: 40, y: 30, button: .left, count: 1), mapping: mapping)
        }
        #expect(!out.ok && poster.sent == [.mouseMove] && ex.held.isEmpty)
    }

    @Test func stopDuringAXVerificationNeverAttemptsAnotherWrite() {
        let ex = Executor(mode: .background, poster: RecordingPoster())
        var allowed = true
        var writes: [String] = []
        let field = Executor.AXTextField(readValue: { "" }, isSettable: { _ in true }, set: { attribute, _ in
            writes.append(attribute)
            allowed = false
            return true
        })
        _ = ex.guardedInput(allowed: { allowed }) {
            ex.axType("停", field: field, planned: []) ?? ExecOutcome(ok: false, via: "none")
        }
        #expect(writes.count == 1)
    }

    private func frame(_ seq: UInt32, changes: FrameChanges? = nil) -> CapturedFrame {
        CapturedFrame(jpeg: Data(), seq: seq, ts: 0, width: 1280, height: 800, display: Self.display,
                      changedRect: [0, 0, 1280, 800], changes: changes)
    }

    @MainActor private func run(_ s: ClientSession, _ line: String, _ seq: UInt32) async throws -> ExecOutcome {
        var result: ExecOutcome?
        s.events.commandDone = { _, out in result = out }
        s.queue = [WireCommand(cmdID: UUID().uuidString, line: line, frameSeq: seq, mode: "dry-run")]
        s.pump()
        for _ in 0..<150 where result == nil { try await Task.sleep(nanoseconds: 5_000_000) }
        return try #require(result)
    }

    @MainActor @Test func holdRechecksTheLastSuccessfulDestinationEvenWhenItNamesANewerFrame() async throws {
        let s = ClientSession(config: SessionConfig())
        s.recordFrame(frame(1))
        let missing = try await run(s, "hold mouse", 1)
        #expect(missing.error == "stale_target")
        let moved = try await run(s, "move 640 400", 1)
        #expect(moved.ok)
        var changes = FrameChanges()
        for i in 127...129 { changes.mark(80 * FrameGate.cols + i) }
        s.recordFrame(frame(2, changes: changes))
        let held = try await run(s, "hold mouse", 2)
        #expect(held.error == "stale_target" && s.simulation.held.isEmpty)
        let staleMove = try await run(s, "move 640 400", 1)
        #expect(staleMove.error == "stale_target")
        let poster = try #require(s.simulation.poster as? RecordingPoster)
        #expect(poster.log.map(\.0.kind) == [.mouseMove])
        let offTarget = try await run(s, "move 100 100", 1)
        #expect(offTarget.ok)
        let approved = try await run(s, "hold mouse right", 2)
        #expect(approved.ok && approved.planned.first?.kind == .mouseDown)
        #expect(approved.planned.first?.x == 100.5 && approved.planned.first?.y == 100.5)
        #expect(s.simulation.held.button == .right)
        s.userStop()
        s.resumeInput()
        let stopped = try await run(s, "hold mouse", 2)
        #expect(stopped.error == "stale_target" && s.simulation.held.isEmpty)
    }

    @MainActor @Test func holdRefusesEvictedOrUnknownFramesAndUsesTheDropPointOfADrag() async throws {
        let s = ClientSession(config: SessionConfig())
        s.recordFrame(frame(1))
        _ = try await run(s, "drag 30 40 85 120", 1)
        let invalid = try await run(s, "hold mouse", 77)
        #expect(invalid.error == "stale_target")
        _ = try await run(s, "drag 30 40 85 120", 1)
        let hold = try await run(s, "hold mouse", 1)
        #expect(hold.planned.first?.x == 85.5 && hold.planned.first?.y == 120.5)
        _ = try await run(s, "release mouse", 1)
        for seq: UInt32 in 2...65 { s.recordFrame(frame(seq, changes: FrameChanges())) }
        let evicted = try await run(s, "hold mouse", 65)
        #expect(evicted.error == "stale_target")
    }

    @MainActor @Test func youngClicksAndBothDragEndpointsAreRecheckedLocally() {
        let s = ClientSession(config: SessionConfig())
        let click = Command.click(x: 640, y: 400, button: .left, count: 1)
        s.recordFrame(frame(1))
        var gate = FrameGate()
        var grid = [UInt8](repeating: 0, count: FrameGate.cols * FrameGate.rows)
        _ = gate.feed(grid, width: 1280, height: 800)
        grid[0] = 100
        grid[grid.count - 1] = 100
        _ = gate.feed(grid, width: 1280, height: 800)
        s.recordFrame(frame(2, changes: gate.changes))
        #expect(s.targetCurrent(click, seq: 1)) // bounding rectangle covers the screen
        let center = 80 * FrameGate.cols + 128
        for offset in -1...1 { grid[center + offset] = 255 }
        _ = gate.feed(grid, width: 1280, height: 800)
        s.recordFrame(frame(3, changes: gate.changes))
        #expect(!s.targetCurrent(click, seq: 1))
        #expect(!s.targetCurrent(.drag(x1: 20, y1: 20, x2: 640, y2: 400), seq: 2))
        #expect(s.targetCurrent(.drag(x1: 20, y1: 20, x2: 620, y2: 200), seq: 2))
        #expect(s.targetCurrent(click, seq: 3))
        var moved = frame(4)
        moved.display.x = 10
        moved.changedRect = []
        s.recordFrame(moved)
        #expect(!s.targetCurrent(click, seq: 3))
    }

    @MainActor @Test func evictedCoordinateFrameNeverFallsBackToCurrentScreen() {
        let s = ClientSession(config: SessionConfig())
        for id: UInt32 in 1...65 { s.recordFrame(frame(id)) }
        #expect(s.frames[1] == nil)
        var errors: [String] = []
        s.events.commandDone = { _, out in errors.append(out.error ?? "") }
        for id: UInt32 in [1, 100] {
            s.queue = [WireCommand(cmdID: String(id), line: "click 24 25", frameSeq: id, mode: "dry-run")]
            s.pump()
        }
        #expect(errors == ["stale_target", "stale_target"])
        #expect(s.targetCurrent(.inspect(x: 0, y: 0, w: 20, h: 20), seq: 1))
        #expect((s.simulation.poster as? RecordingPoster)?.log.isEmpty == true)
    }

    @MainActor @Test func stopDoesNotWaitForABusyExecutor() {
        let s = ClientSession(config: SessionConfig())
        let gate = DispatchSemaphore(value: 0)
        s.work.async { _ = gate.wait(timeout: .now() + 1) }
        defer { gate.signal() }
        let start = Date()
        s.userStop()
        #expect(Date().timeIntervalSince(start) < 0.25)
        #expect(s.stopped && s.connection.sentEvents == 1)
    }
}
