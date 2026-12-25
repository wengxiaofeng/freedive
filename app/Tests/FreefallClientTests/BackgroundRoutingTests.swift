import CoreGraphics
import Foundation
import FreefallCore
import Testing
@testable import FreefallClient

/// No events are posted. Simulate a second display with a negative origin.
@Suite struct BackgroundRoutingTests {
    let point = CGPoint(x: -220, y: 168)
    let first = CGEventPoster.MouseWindow(id: 55, frame: CGRect(x: -300, y: 80, width: 200, height: 240))
    let other = CGEventPoster.MouseWindow(id: 56, frame: CGRect(x: -275, y: 130, width: 200, height: 240))
    let pid: pid_t = 42

    @Test func onlyTheTopMatchingVisibleWindowOfTheTargetMayReceiveAClick() {
        func row(_ w: CGEventPoster.MouseWindow, owner: pid_t = 42, alpha: Double = 1, layer: Int = 0) -> [String: Any] {
            [kCGWindowOwnerPID as String: owner, kCGWindowLayer as String: layer, kCGWindowAlpha as String: alpha,
             kCGWindowNumber as String: w.id, kCGWindowBounds as String: [
                "X": w.frame.minX, "Y": w.frame.minY, "Width": w.frame.width, "Height": w.frame.height,
             ]]
        }
        let rows = [row(other, owner: 7), row(other, alpha: 0), row(other, layer: 1), row(first), row(other)]
        #expect(CGEventPoster.window(pid: pid, at: point, in: rows) == first)
        #expect(CGEventPoster.window(pid: pid, at: .zero, in: rows) == nil)
        #expect(CGEventPoster.window(pid: pid, at: point, in: Array(rows.prefix(3))) == nil)
    }

    @Test func downRechecksWindowAndDragAndReleaseStayBound() throws {
        let poster = CGEventPoster()
        let target = PostTarget.process(pid)
        poster.windowAt = { _, _ in first }
        let initial = try poster.destination(.mouseMove, at: point, target: target)
        poster.didPost(.mouseMove, at: point, to: target, window: initial)
        poster.windowAt = { _, _ in other }
        #expect(throws: PostError.windowChanged) { try poster.destination(.mouseDown, at: point, target: target) }
        poster.windowAt = { _, _ in nil }
        #expect(throws: PostError.noWindow) { try poster.destination(.mouseDown, at: point, target: target) }
        #expect(throws: PostError.noWindow) { try poster.destination(.mouseUp, at: point, target: target) }
        poster.windowAt = { _, _ in first }
        let hit = try poster.destination(.mouseDown, at: point, target: target)
        poster.didPost(.mouseDown, at: point, to: target, window: hit)
        poster.windowAt = { _, _ in other }
        #expect(try poster.destination(.mouseDrag, at: .zero, target: target) == first)
        #expect(try poster.destination(.mouseUp, at: .zero, target: target) == first)
        poster.didPost(.mouseUp, at: .zero, to: target, window: hit)
        #expect(throws: PostError.noWindow) { try poster.destination(.mouseUp, at: point, target: target) }
        #expect(try poster.destination(.mouseDown, at: point, target: .system) == nil)
    }
}
