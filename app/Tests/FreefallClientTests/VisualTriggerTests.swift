import CoreGraphics
import Foundation
import Testing
import FreefallCore
@testable import FreefallClient

/// No application input or screen capture. Encode synthetic rows from the top down.
@Suite struct VisualTriggerTests {
    private let line = ##"watch_until {"condition":{"type":"color_ratio","region":[0,0,1,1],"color":"#FF0000","tolerance":20,"min_ratio":0.6},"start_action":"play","on_match":"pause","timeout_ms":30000}"##

    @Test func transientSurfacesDoNotAuthorizeAnotherWindow() throws {
        let process = try #require(ProcessIdentity.of(getpid()))
        let display = DisplayGeometry(id: 1, x: 30, y: 20, widthPt: 160, heightPt: 90, scale: 2)
        var frame = CapturedFrame(jpeg: Data(), seq: 1, ts: 0, width: 320, height: 180,
                                  display: display, changedRect: [], windows: 1, windowIDs: [19])
        let target = VisualWatch.Target(process: process, window: 19, mapping: frame.mapping)
        #expect(target.check(frame, bound: process) == .sample)
        #expect(target.check(frame, bound: nil) == .cancel)
        frame.windowIDs = [44, 19]
        frame.windows = 2
        #expect(frame.soleWindow == nil)
        #expect(target.check(frame, bound: process) == .skip)
        frame.windowIDs = [19]
        frame.windows = 1
        #expect(target.check(frame, bound: process) == .sample)
        frame.windowIDs = [44] // Same screen position, different document.
        #expect(target.check(frame, bound: process) == .cancel)
        frame.windowIDs = [19]
        frame.display.x += 20
        #expect(target.check(frame, bound: process) == .cancel)
    }

    private func jpeg(_ pixel: (Int, Int) -> UInt32) throws -> Data {
        let w = 256, h = 128
        var data = Data()
        for y in 0..<h {
            for x in 0..<w {
                let value = pixel(x, y)
                data.append(UInt8(value >> 16))
                data.append(UInt8((value >> 8) & 255))
                data.append(UInt8(value & 255))
                data.append(255)
            }
        }
        let info = CGBitmapInfo.byteOrder32Big.union(CGBitmapInfo(rawValue: CGImageAlphaInfo.noneSkipLast.rawValue))
        let space = try #require(CGColorSpace(name: CGColorSpace.sRGB))
        let source = try #require(CGDataProvider(data: data as CFData))
        let image = try #require(CGImage(width: w, height: h, bitsPerComponent: 8, bitsPerPixel: 32,
                                         bytesPerRow: w * 4, space: space, bitmapInfo: info, provider: source,
                                         decode: nil, shouldInterpolate: false, intent: .defaultIntent))
        return try #require(ScreenCapturer.jpeg(image, quality: 0.95))
    }

    @Test func parseOnlySupportedActionsAndDefaults() throws {
        let trigger = try #require(VisualTrigger(line: line))
        #expect(trigger.timeoutMS == 30_000)
        #expect(trigger.startPlayback && trigger.pauseOnMatch)
        let notify = ##"watch_until  { "condition": {"type":"color_ratio","color":"#aabbcc","min_ratio":0.01}, "on_match":"notify","timeout_ms":500 }"##
        let plain = try #require(VisualTrigger(line: notify))
        #expect(plain.timeoutMS == 500 && !plain.startPlayback && !plain.pauseOnMatch)
        let pause = line.replacingOccurrences(of: "play", with: "none").replacingOccurrences(of: "30000", with: "60000")
        let one = try #require(VisualTrigger(line: pause))
        #expect(one.timeoutMS == 60_000 && !one.startPlayback && one.pauseOnMatch)
        #expect(VisualTrigger(line: "\t" + line) == nil)
        #expect(VisualTrigger(line: line + String(repeating: " ", count: 1024 - line.utf8.count)) != nil)
        #expect(VisualTrigger(line: line + String(repeating: " ", count: 1025 - line.utf8.count)) == nil)
    }

    @Test func rejectUnsupportedAndAmbiguousCommands() {
        for (original, replacement) in [
            ("watch_until ", "watch_until"), ("watch_until", "watch"), ("play", "type"),
            ("play", "play; open"), ("pause", "notify"), ("pause", "press space"),
            ("color_ratio", "custom"), ("color_ratio", "颜色"),
            ("#FF0000", "FF0000"), ("#FF0000", "#GG0000"), ("#FF0000", "#ff000000"),
            ("30000", "499"), ("30000", "60001"), ("30000", "500.0"), ("30000", "null"),
            (":20,", ":true,"), (":20,", ":61,"), (":20,", ":-1,"), (":20,", ":4.2,"),
            ("0.6", "true"), ("0.6", "NaN"), ("0.6", "1e400"), ("0.6", "0.009"), ("0.6", "1.1"),
            ("0.6", #""1""#), ("0.6", "null"), ("0.6", "0.6,"), ("0.6", #"0.6,"x":1"#),
            ("[0,0,1,1]", "[false,0,1,1]"), ("[0,0,1,1]", "[0,0,1,1,]"), ("[0,0,1,1]", "[0,0,1]"),
            ("[0,0,1,1]", "[0,0,0,1]"), ("[0,0,1,1]", "[0,0,1,-1]"), ("[0,0,1,1]", "[0,0.5,1,0.6]"),
            ("[0,0,1,1]", "null"), ("30000", #"30000,"exec":"play""#),
            ("30000", #"30000,"timeout_ms":500"#), ("0.6", #"0.6,"min_ratio":1"#),
        ] {
            let bad = line.replacingOccurrences(of: original, with: replacement)
            #expect(VisualTrigger(line: bad) == nil, "\(original) → \(replacement)")
        }
        #expect(VisualTrigger(line: line + "\n") == nil)
        #expect(VisualTrigger(line: line + " press space") == nil)
        #expect(VisualTrigger(line: "watch_until {}") == nil)
    }

    @Test func normalizedTopLeftRegionAndMinimumCoverage() throws {
        let image = try jpeg { x, y in
            if y < 64 { return x < 128 ? 0xff0000 : 0x00ff00 }
            return x < 128 ? 0x0000ff : 0x808080
        }
        let full = try #require(VisualTrigger(line: line))
        #expect(full.matches(image) == false)
        for (box, hex) in [("[0,0,0.5,0.5]", "#FF0000"), ("[0.5,0,0.5,0.5]", "#00FF00"),
                           ("[0,0.5,0.5,0.5]", "#0000FF"), ("[0.5,0.5,0.5,0.5]", "#808080")] {
            let cmd = line.replacingOccurrences(of: "[0,0,1,1]", with: box)
                .replacingOccurrences(of: "#FF0000", with: hex)
            let trigger = try #require(VisualTrigger(line: cmd))
            #expect(trigger.matches(image) == true, "\(box) should match \(hex)")
        }
        let lower = try #require(VisualTrigger(line: line.replacingOccurrences(of: "0.6", with: "0.20")))
        #expect(lower.matches(image) == true)
    }

    @Test func hueWrapBrightnessAndInvalidData() throws {
        let red = try #require(VisualTrigger(line: line))
        for (rgb, matches): (UInt32, Bool) in [(0xff001c, true), (0xff2a00, true), (0xffa000, false),
                                                (0x000000, false), (0x808080, false), (0xffffff, false),
                                                (0x171111, false), (0x0000ff, false)] {
            let frame = try jpeg { _, _ in rgb }
            #expect(red.matches(frame) == matches)
        }
        let white = try #require(VisualTrigger(line: line.replacingOccurrences(of: "#FF0000", with: "#ffffff")))
        let blackFrame = try jpeg { _, _ in 0 }
        #expect(white.matches(blackFrame) == false)
        #expect(red.matches(Data()) == nil)
        #expect(red.matches(Data([1, 2, 3])) == nil)
        #expect(red.matches(blackFrame.prefix(blackFrame.count / 2)) == nil)
    }
}

extension VisualTriggerTests {
    /// Drain both queues without assuming a fixed scheduling delay.
    @MainActor private func drain(_ worker: DispatchQueue) async {
        await withCheckedContinuation { c in
            worker.async { DispatchQueue.main.async { c.resume() } }
        }
    }

    @Test @MainActor func armBeforePlaybackAndPauseOnce() async throws {
        let spec = try #require(VisualTrigger(line: line))
        let ordinary = try jpeg { _, _ in 0x3188C2 }
        let hit = try jpeg { _, _ in 0xEC1200 }
        for alreadyMatched in [false, true] {
            let worker = DispatchQueue(label: "trigger.test")
            var actions: [Bool] = []
            var receipts: [ExecOutcome] = []
            var prepares = 0
            let watch = VisualWatch(spec, queue: worker, allowed: { true }, prepare: {
                prepares += 1
                return true
            }, control: { playing, allowed in
                actions.append(playing)
                return allowed()
            }, completion: { receipts.append($0) })
            if !alreadyMatched {
                watch.sample(ordinary)
                await drain(worker)
                watch.sample(ordinary)
                await drain(worker)
                #expect(actions == [true])
                #expect(receipts.isEmpty)
            }
            watch.sample(hit)
            await drain(worker)
            watch.sample(hit)
            await drain(worker)
            #expect(prepares == 1)
            #expect(actions == (alreadyMatched ? [false] : [true, false]))
            #expect(receipts.count == 1)
            #expect(receipts.first?.observed["watch"] == "paused")
        }
    }

    @Test @MainActor func cancellationRevokesQueuedFrames() async throws {
        let spec = try #require(VisualTrigger(line: line))
        let hit = try jpeg { _, _ in 0xEC1200 }
        let worker = DispatchQueue(label: "trigger.cancel")
        worker.suspend()
        var actions = 0
        let watch = VisualWatch(spec, queue: worker, allowed: { true }, prepare: { true },
                                control: { _, _ in actions += 1; return true },
                                completion: { _ in actions += 1 })
        watch.sample(hit)
        watch.cancel()
        worker.resume()
        await drain(worker)
        #expect(actions == 0)
    }

    @Test @MainActor func timeoutCannotPerformInput() async throws {
        let spec = try #require(VisualTrigger(line: line.replacingOccurrences(of: "30000", with: "500")))
        var receipts: [ExecOutcome] = []
        let worker = DispatchQueue(label: "trigger.timeout")
        let watch = VisualWatch(spec, queue: worker, allowed: { true }, prepare: { true },
                                control: { _, _ in Issue.record("Unexpected action"); return false },
                                completion: { receipts.append($0) })
        try await Task.sleep(nanoseconds: 650_000_000)
        watch.sample(try jpeg { _, _ in 0xEC1200 })
        await drain(worker)
        #expect(receipts.count == 1)
        #expect(receipts.first?.error == "watch_timeout")
    }

    @Test @MainActor func observationDoesNotEvenInspectPlayback() async throws {
        let spec = try #require(VisualTrigger(line: line.replacingOccurrences(of: "play", with: "none")
            .replacingOccurrences(of: "pause", with: "notify")))
        var receipts: [ExecOutcome] = []
        let worker = DispatchQueue(label: "trigger.read")
        let watch = VisualWatch(spec, queue: worker, allowed: { true },
                                prepare: { Issue.record("Unexpected media target"); return false },
                                control: { _, _ in Issue.record("Unexpected action"); return false },
                                completion: { receipts.append($0) })
        watch.sample(try jpeg { _, _ in 0xEC1200 })
        await drain(worker)
        #expect(receipts.first?.observed["watch"] == "matched")
    }
}
