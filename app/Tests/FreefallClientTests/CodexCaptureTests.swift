import Foundation
import ScreenCaptureKit
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Replace only the stream's updateConfiguration call. No screen access.
@MainActor @Suite struct CodexCaptureTests {
    private func session(_ provider: String?, adaptive: Bool = true) -> (ClientSession, ScreenCapturer) {
        var config = SessionConfig()
        config.captureEnabled = false
        config.capture.adaptiveFPS = adaptive
        let s = ClientSession(config: config)
        var data: [String: JSONValue] = ["session": "s1"]
        if let provider { data["provider"] = .string(provider) }
        s.handle(Envelope(type: EventType.sessionCreated, ts: 0, data: .object(data)))
        let c = s.newCapturer()
        c.updateRate = { _, done in done(nil) }
        s.capturer = c
        return (s, c)
    }

    private func label(_ s: ClientSession, _ value: String) {
        s.handle(Envelope(type: EventType.labelUpdated, ts: 0, data: ["label": .string(value)]))
    }

    private func fps(_ c: ScreenCapturer) -> Double {
        c.queue.sync {}  // rate request
        return c.queue.sync { c.samplingFPS }  // completion
    }

    @Test func equalLumaColorChangesReachTheBrainWithoutWaitingForAHeartbeat() {
        let w = FrameGate.cols, h = FrameGate.rows
        var pixels = [UInt8](repeating: 0, count: w * h * 4)
        let i = (9 * w + 7) * 4
        func grid(_ color: Bool) -> [UInt8] {
            pixels.withUnsafeBytes {
                FrameGate.grid(bytes: $0.baseAddress!, width: w, height: h, bytesPerRow: w * 4, color: color)
            }
        }
        pixels[i + 2] = 255
        let luma = grid(false)
        var gate = FrameGate()
        #expect(gate.feed(grid(true), width: w, height: h) == [0, 0, w, h])
        pixels[i + 2] = 0
        pixels[i + 1] = 130
        #expect(luma == grid(false))
        #expect(gate.feed(grid(true), width: w, height: h) == [7, 9, 1, 1])
        #expect(gate.feed(grid(true), width: w, height: h) == nil)
    }

    @Test func samplingFollowsPlanningWithoutChangingLiveOrExplicitRates() {
        for provider in ["chatgpt:", "codex:default", "chatgpt:model", " ChatGPT ", "codex", " CODEX : default"] {
            let (s, c) = session(provider)
            #expect(fps(c) == 4)
            label(s, "Thinking")
            #expect(fps(c) == 15)
            #expect(c.sampleColor)
            label(s, "Waiting for you")
            #expect(fps(c) == 4)
            #expect(!c.sampleColor)
            label(s, "Working")
            #expect(fps(c) == 15)
            s.handle(Envelope(type: EventType.liveState, ts: 0, data: ["on": true]))
            #expect(fps(c) == 4)
            s.handle(Envelope(type: EventType.liveState, ts: 0, data: ["on": false]))
            #expect(fps(c) == 15)
            label(s, "Listening")
            #expect(fps(c) == 4)
            label(s, "Thinking")
            #expect(fps(c) == 15)
            s.userStop()
            #expect(fps(c) == 4)
            s.close()
        }
        for (provider, adaptive) in [(nil, true), ("openai:other", true), ("codex-like:x", true), ("chatgpt:default", false)] {
            let (s, c) = session(provider, adaptive: adaptive)
            label(s, "Thinking")
            #expect(fps(c) == 4)
            s.close()
        }
    }

    @Test func aStopDuringAnUpdateRestoresTheOriginalRateAndPreservesTheCrop() throws {
        let (s, c) = session("codex:")
        defer { s.close() }
        c.fullDisplay = DisplayGeometry(id: 7, x: 0, y: 0, widthPt: 800, heightPt: 600, scale: 2)
        c.display = DisplayGeometry(id: 7, x: 20, y: 40, widthPt: 300, heightPt: 200, scale: 2)
        var configs: [SCStreamConfiguration] = []
        var finish: ((Error?) -> Void)?
        c.updateRate = { cfg, done in configs.append(cfg); finish = done }
        label(s, "Thinking")
        label(s, "Working")
        s.userStop()
        c.queue.sync {}
        #expect(configs.map { $0.minimumFrameInterval.timescale } == [15])
        let faster = try #require(finish)
        faster(nil)
        c.queue.sync {}
        #expect(configs.map { $0.minimumFrameInterval.timescale } == [15, 4])
        #expect(configs.allSatisfy { $0.sourceRect == CGRect(x: 20, y: 40, width: 300, height: 200) })
        let slower = try #require(finish)
        slower(nil)
        #expect(fps(c) == 4)
    }

    @Test func watchSamplesColorWithoutTreatingTypingAsTakeover() {
        for provider in ["codex:", "openai:other"] {
            let (s, c) = session(provider)
            label(s, "Watching")
            #expect(fps(c) == 15 && c.sampleColor)
            #expect(BuddyState(label: "Watching").word == "Watching")
            #expect(!s.acceptsTakeover)
            label(s, "Listening")
            #expect(fps(c) == 4 && !c.sampleColor)
            s.close()
        }
    }

    @Test func aDisplayMoveDefersTheRateChangeUntilTheNewGeometryIsLive() throws {
        let movement = DisplayMoveTests()
        let (c, box) = try movement.capturer()
        var sizes: [Int] = []
        c.updateRate = { cfg, done in sizes.append(cfg.width); done(nil) }
        box.windows = [DisplayMoveTests.onSecond]
        try movement.frame(c)
        c.setCodexPlanning(true)
        #expect(fps(c) == 4 && sizes.isEmpty)
        let next = DisplayGeometry(id: 2, x: 0, y: 0, widthPt: 120, heightPt: 60, scale: 2)
        try movement.answer(box, ScreenCapturer.DisplayMove(full: next, area: next, filter: nil))
        #expect(fps(c) == 15 && sizes == [240])
        #expect(c.configuration(for: next).minimumFrameInterval.timescale == 15)
    }
}
