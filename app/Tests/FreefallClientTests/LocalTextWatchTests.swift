import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Only synthetic frames are submitted. No stream is started.
@Suite @MainActor struct LocalTextWatchTests {
    private let box = CGRect(x: 0.2, y: 0.7, width: 0.2, height: 0.2)
    private func frame(_ id: UInt32) -> CapturedFrame {
        let display = DisplayGeometry(id: 9, x: 80, y: 20, widthPt: 1000, heightPt: 500, scale: 1)
        return CapturedFrame(jpeg: Data([1, 2]), seq: id, ts: 0.7 * Double(id - 1), width: 1000, height: 500,
                             display: display, changedRect: [0, 0, 1000, 500])
    }

    private func idleSession(_ cfg: SessionConfig = SessionConfig()) -> ClientSession {
        let s = ClientSession(config: cfg)
        s.brainVerified = true
        s.capturer = s.newCapturer()
        return s
    }

    private func eventually(_ done: () -> Bool) async {
        for _ in 0..<150 {
            if done() { return }
            try? await Task.sleep(nanoseconds: 5_000_000)
        }
        #expect(done())
    }

    @Test func localSyntaxMatchesBilingualTextAndFlipsTheVerticalAxis() {
        #expect(LocalTextWatchStatus.term(in: "/OCR   Download complete ") == "Download complete")
        #expect(LocalTextWatchStatus.term(in: "/找字　下载完成") == "下载完成")
        #expect(LocalTextWatchStatus.term(in: "/ocr") == "")
        #expect(LocalTextWatchStatus.term(in: "Look for /ocr") == nil)
        #expect(LocalTextWatch.match("下载完成 １２３", term: "完成 123") != nil)
        #expect(LocalTextWatch.match("READY", term: "ready") != nil)
        #expect(LocalTextWatch.match("uploading", term: "done") == nil)
        let p = LocalTextWatch.pixel(CGRect(x: 0, y: 0.5, width: 0.5, height: 0.5), width: 1000, height: 500)
        #expect(p?.x == 250 && p?.y == 125)
        #expect(LocalTextWatch.pixel(.null, width: 100, height: 100) == nil)
    }

    @Test func aHitNeedsACurrentFrameAndSendsNoCommandsOrEvents() async {
        let s = idleSession()
        s.localTextWatch = LocalTextWatch { [box] _, _ in box }
        var results: [LocalTextWatchStatus] = []
        s.events.localTextWatch = { results.append($0) }
        #expect(s.watchLocalText("完成"))
        s.recordFrame(frame(1))
        s.observeLocalText(frame(1))
        s.recordFrame(frame(2)) // stale before the background worker returns
        await eventually { !s.localTextWatch.working }
        #expect(results == [.watching])
        s.observeLocalText(frame(2))
        await eventually { !s.localTextWatch.working }
        #expect(results == [.watching, .found])
        #expect(!s.localTextWatch.running && !s.inputUnfinished)
        #expect(s.connection.sentEvents == 0)
    }

    @Test func staleRecognitionCannotCompleteAnotherWatchOrOutliveStop() async {
        let s = idleSession()
        s.localTextWatch = LocalTextWatch { [box] _, _ in box }
        var results: [LocalTextWatchStatus] = []
        s.events.localTextWatch = { results.append($0) }
        s.watchLocalText("old")
        s.recordFrame(frame(1))
        s.observeLocalText(frame(1))
        s.watchLocalText("new")
        await eventually { !s.localTextWatch.working }
        #expect(results == [.watching, .cancelled, .watching])
        s.observeLocalText(frame(1))
        s.userStop()
        await eventually { !s.localTextWatch.working }
        #expect(results.last == .cancelled && !results.contains(.found))
        #expect(!s.localTextWatch.running && s.stopped)
    }

    @Test func privacyAndSessionChecksFailClosed() {
        var cfg = SessionConfig()
        cfg.captureEnabled = false
        #expect(!idleSession(cfg).watchLocalText("x"))
        cfg.captureEnabled = true
        cfg.capture.includeOwnWindows = true
        #expect(!idleSession(cfg).watchLocalText("x"))
        cfg.capture.includeOwnWindows = false
        cfg.capture.hidePasswordManagers = false
        #expect(!idleSession(cfg).watchLocalText("x"))
        cfg.capture.hidePasswordManagers = true
        cfg.brainURL = URL(string: "wss://remote.example/v1/session")!
        #expect(!idleSession(cfg).watchLocalText("x"))
        let s = idleSession()
        s.framesHeld = (.noAccess, 0)
        #expect(!s.watchLocalText("x"))
        s.framesHeld = nil
        s.brainVerified = false
        #expect(!s.watchLocalText("x"))
        #expect(!s.capabilities.contains("watch.review"))
        cfg.reviewFollowups = true
        #expect(idleSession(cfg).capabilities.contains("watch.review"))
    }

    @Test func deadlineAndRecognitionErrorsClearTheTerm() async {
        enum Failure: Error { case test }
        let watch = LocalTextWatch { _, _ in throw Failure.test }
        var results: [LocalTextWatchStatus] = []
        watch.onStatus = { results.append($0) }
        watch.start("first", timeout: 0.01)
        await eventually { !watch.running }
        watch.start("second")
        watch.sample(frame(1)) { _, _ in true }
        await eventually { !watch.running }
        #expect(results == [.watching, .timedOut, .watching, .failed])
    }
}
