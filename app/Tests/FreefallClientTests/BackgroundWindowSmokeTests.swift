import AppKit
import FreefallCore
import Testing
@testable import FreefallClient

/// FREEFALL_TEST_PID_CLICK=1 app/scripts/test.sh --filter BackgroundWindowSmokeTests
/// Only a newly launched child fixture is targeted, never the HID stream.
@Suite(.enabled(if: ProcessInfo.processInfo.environment["FREEFALL_TEST_PID_CLICK"] == "1"))
struct BackgroundWindowSmokeTests {
    @MainActor @Test func backgroundMouseEventsReachTheIntendedView() throws {
        let process = Process()
        let app = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        process.executableURL = app.appendingPathComponent(".build/debug/FixtureApp")
        process.environment = ["FIXTURE_SCENARIO": "pid-click"]
        let pipe = Pipe()
        process.standardOutput = pipe
        try process.run()
        defer { if process.isRunning { process.terminate() } }
        let pid = process.processIdentifier
        let target = CGPoint(x: 170, y: CGDisplayBounds(CGMainDisplayID()).height - 190)
        let deadline = Date().addingTimeInterval(2)
        func ready() -> Bool {
            CGEventPoster.window(pid: pid, at: target)?.frame.size == CGSize(width: 196, height: 128)
        }
        while !ready() && Date() < deadline && process.isRunning { Thread.sleep(forTimeInterval: 0.01) }
        try #require(ready())
        let poster = CGEventPoster()
        func click(_ offset: CGFloat, button: MouseButton = .left, count: Int = 1) throws {
            try #require(process.isRunning)
            let x = target.x + offset
            try poster.post(OSEvent(.mouseMove, x: x, y: target.y), to: .process(pid))
            for index in 1...count {
                for kind in [OSEvent.Kind.mouseDown, .mouseUp] {
                    try poster.post(OSEvent(kind, x: x, y: target.y, button: button, clickState: index), to: .process(pid))
                }
            }
        }
        try click(0)
        try click(12, count: 2)
        try click(25, button: .right)
        try click(89)
        process.waitUntilExit()
        let result = String(decoding: pipe.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
        #expect(result.split(separator: "\n").map(String.init) == [
            "down 53 39 1", "up 53 39 1",
            "down 65 39 1", "up 65 39 1", "down 65 39 2", "up 65 39 2",
            "right-down 78 39 1", "right-up 78 39 1", "button",
        ])
    }
}
