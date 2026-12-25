import CoreVideo
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Public #1307: on a quiet 1x external display ScreenCaptureKit sent no
/// callbacks for 8.9 s, and the heartbeat ran only inside a callback. A
/// watchdog now asks for one fresh screenshot when the stream is silent for
/// a whole heartbeat, and handles it like a stream frame.
@Suite struct QuietStreamTests {
    final class Box: @unchecked Sendable {
        var frames: [CapturedFrame] = []
        var asked = 0
        var pending: ((CVPixelBuffer?) -> Void)?
    }

    /// A capturer on SecureFieldMaskTests' 80x60 pt area, nothing to mask,
    /// whose stream and last frame are both `quiet` seconds old.
    func capturer(quiet: Double, answer: Bool = true) throws -> (ScreenCapturer, Box) {
        let box = Box()
        let c = ScreenCapturer(options: CaptureOptions(), clock: SessionClock()) { box.frames.append($0) }
        c.display = SecureFieldMaskTests.area
        c.fullDisplay = SecureFieldMaskTests.area
        c.secureFields = { _ in .mask([]) }
        let now = c.clock.now()
        c.lastCallback = now - quiet
        c.lastSent = now - quiet
        let pb = try SecureFieldMaskTests.white()
        c.snapshot = { cfg, done in
            box.asked += 1
            #expect(cfg.width == 160 && cfg.height == 120)  // the stream's own configuration
            if answer { done(pb) } else { box.pending = done }
        }
        return (c, box)
    }

    /// Wait until what the capture queue was given has run.
    func drain(_ c: ScreenCapturer) { c.queue.sync {} }

    @Test func launchGetsNewPixelsEvenOnAnUnchangedDisplay() throws {
        let (c, box) = try capturer(quiet: 0.02)
        let pb = try SecureFieldMaskTests.white()
        c.process(pb, status: .complete, displayTime: nil, captured: c.clock.now())
        let before = box.frames.count
        let opened = c.clock.now()
        c.requestPostOpenFrame(after: opened)
        drain(c); drain(c)
        #expect(box.asked == 1 && box.frames.count == before + 1)
        #expect(try #require(box.frames.last?.captured) >= opened)
        c.process(pb, status: .complete, displayTime: nil, captured: c.clock.now())
        #expect(box.frames.count == before + 1)
    }

    @Test func launchRefreshRespectsHoldsAndDoesNotRaceTheStream() throws {
        let (c, box) = try capturer(quiet: 0.1, answer: false)
        let pb = try SecureFieldMaskTests.white()
        c.requestPostOpenFrame(after: c.clock.now())
        drain(c)
        c.lastCallback = c.clock.now()
        c.process(pb, status: .complete, displayTime: nil, captured: c.lastCallback)
        box.pending?(pb)
        drain(c)
        #expect(box.asked == 1 && box.frames.count == 1)
        let (held, heldBox) = try capturer(quiet: 0.1)
        held.secureFields = { _ in .hold(.focusedUnknown) }
        held.requestPostOpenFrame(after: held.clock.now())
        drain(held); drain(held)
        #expect(heldBox.asked == 1 && heldBox.frames.isEmpty)
        held.stop()
        held.requestPostOpenFrame(after: held.clock.now())
        drain(held)
        #expect(heldBox.asked == 1)
    }

    @Test func lateEncodingAndIdleCallbacksCannotDelayLaunchRefresh() throws {
        let (c, box) = try capturer(quiet: 0.02, answer: false)
        let pb = try SecureFieldMaskTests.white()
        let opened = c.clock.now()
        c.process(pb, status: .complete, displayTime: nil, captured: opened - 0.01)
        #expect(c.lastSent >= opened && box.frames.count == 1)
        c.requestPostOpenFrame(after: opened)
        drain(c)
        #expect(box.asked == 1)
        c.lastCallback = c.clock.now()
        c.process(pb, status: .idle, displayTime: nil, captured: opened - 0.01)
        box.pending?(pb)
        drain(c)
        #expect(box.frames.count == 2)
        #expect(try #require(box.frames.last?.captured) >= opened)
    }

    @Test func launchDuringAnOlderSnapshotCoalescesIntoOneFreshRequest() throws {
        let (c, box) = try capturer(quiet: 1.5, answer: false)
        let pb = try SecureFieldMaskTests.white()
        c.quietTick()
        let opened = c.clock.now()
        c.requestPostOpenFrame(after: opened)
        drain(c)
        #expect(box.asked == 1 && box.frames.isEmpty)
        box.pending?(pb)
        drain(c)
        #expect(box.asked == 2 && box.frames.isEmpty)
        box.pending?(pb)
        drain(c)
        #expect(box.frames.count == 1)
        #expect(try #require(box.frames.last?.captured) >= opened)
    }

    @Test func aSilentStreamGetsAFreshPictureAsAHeartbeat() throws {
        let (c, box) = try capturer(quiet: 1.5)
        let before = c.clock.now()
        c.quietTick()
        drain(c)
        #expect(box.asked == 1)
        let frame = try #require(box.frames.first)
        // Dated no earlier than the request: new pixels, not an old frame re-stamped.
        let captured = try #require(frame.captured)
        #expect(captured >= before && captured <= frame.ts)
        #expect(c.framesSeen == 1 && c.framesSent == 1)
        // Sent just now: no second request until another heartbeat passes.
        c.quietTick()
        drain(c)
        #expect(box.asked == 1 && box.frames.count == 1)
    }

    @Test func aStreamThatCallsBackOrJustSentNeedsNoSnapshot() throws {
        let (c, box) = try capturer(quiet: 1.5)
        c.lastCallback = c.clock.now()  // idle callbacks keep coming
        c.quietTick()
        let (d, dbox) = try capturer(quiet: 1.5)
        d.lastSent = d.clock.now()  // a frame just went out
        d.quietTick()
        let (e, ebox) = try capturer(quiet: 0.2)  // under a heartbeat
        e.quietTick()
        drain(c); drain(d); drain(e)
        #expect(box.asked == 0 && dbox.asked == 0 && ebox.asked == 0)
    }

    @Test func oneRequestAtATimeAndACallbackMeanwhileWins() throws {
        let (c, box) = try capturer(quiet: 1.5, answer: false)
        c.quietTick()
        c.quietTick()  // still waiting for the first
        #expect(box.asked == 1)
        let pb = try SecureFieldMaskTests.white()
        c.lastCallback = c.clock.now()  // the stream spoke while the snapshot was taken
        box.pending?(pb)
        drain(c)
        #expect(box.frames.isEmpty && !c.snapshotPending)
    }

    /// The system stopped the stream: its silence is not a quiet screen.
    @Test func aStreamTheSystemStoppedIsNoLongerWatched() throws {
        let (c, _) = try capturer(quiet: 0)
        var stops = 0
        c.onStop = { _ in stops += 1 }
        c.startWatchdog()
        #expect(c.watchdog != nil)
        c.streamStopped(NSError(domain: "SCStreamErrorDomain", code: -3815))
        drain(c)
        #expect(c.watchdog == nil && stops == 1 && !c.stopped)
    }

    @Test func theSnapshotGoesThroughTheSameMaskAndHolds() throws {
        let (c, box) = try capturer(quiet: 1.5)
        c.secureFields = { _ in .hold(.focusedUnknown) }
        c.quietTick()
        drain(c)
        #expect(box.asked == 1 && box.frames.isEmpty)  // held like any frame
        let (s, sbox) = try capturer(quiet: 1.5)
        s.stop()
        s.quietTick()
        drain(s)
        #expect(sbox.asked == 0 && sbox.frames.isEmpty)
        // A snapshot that failed sends nothing and allows the next try.
        let (f, fbox) = try capturer(quiet: 1.5)
        f.snapshot = { _, done in fbox.asked += 1; done(nil) }
        f.quietTick()
        drain(f)
        #expect(fbox.asked == 1 && fbox.frames.isEmpty && !f.snapshotPending)
    }
}
