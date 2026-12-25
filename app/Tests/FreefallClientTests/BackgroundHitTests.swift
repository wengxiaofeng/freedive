import ApplicationServices
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Synthetic Quartz rows and a recording poster. Nothing targets a running app.
@Suite struct BackgroundHitTests {
    private let map = Mapping(shotW: 1280, shotH: 800,
                              display: DisplayGeometry(id: 1, x: -1600, y: 40, widthPt: 1600, heightPt: 1000, scale: 2))
    private let click = Command.click(x: 58, y: 368, button: .left, count: 1)

    @Test func transparentAndExcludedWindowsDoNotStealTheHit() {
        func row(_ pid: pid_t, alpha: Double = 1) -> [String: Any] {
            [kCGWindowOwnerPID as String: pid, kCGWindowLayer as String: 0, kCGWindowAlpha as String: NSNumber(value: alpha),
             kCGWindowBounds as String: ["X": -1600, "Y": 40, "Width": 1600, "Height": 1000] as [String: CGFloat]]
        }
        let rows = [row(11), row(22, alpha: 0), row(33), row(44)]
        #expect(Apps.pidAt(CGPoint(x: -1527, y: 500), in: rows, excluding: [11]) == 33)
        #expect(Apps.pidAt(CGPoint(x: 0, y: 500), in: rows, excluding: []) == nil)
    }

    @Test func noWindowAtAPointNeverBorrowsTheKeyRecipient() {
        let poster = RecordingPoster()
        let ex = Executor(mode: .background, poster: poster)
        ex.frontmostPID = { 111 }
        ex.pidUnder = { _, _ in nil }
        #expect(ex.targetPID(at: nil) == 111)
        for cmd: Command in [click, .double(x: 58, y: 368), .drag(x1: 58, y1: 368, x2: 90, y2: 410),
                             .scroll(x: 58, y: 368, dx: 0, dy: 120)] {
            let out = ex.execute(cmd, mapping: map)
            #expect(!out.ok && out.error == "no_target_app")
        }
        #expect(poster.log.isEmpty)
        ex.resolveOpen = { _ in .app(path: "/Fake.app") }
        ex.performOpen = { _, _ in nil }
        ex.runningPID = { _ in 222 }
        #expect(ex.execute(.open(target: "Fake"), mapping: nil).ok)
        #expect(ex.targetPID(at: nil) == 222)
        #expect(ex.execute(click, mapping: map).error == "no_target_app")
        #expect(poster.log.isEmpty && ex.targetPID(at: nil) == 222)
    }

    @Test func losingTheHitReleasesTheModifierOnItsOriginalProcess() {
        let poster = RecordingPoster()
        let ex = Executor(mode: .background, poster: poster)
        ex.frontmostPID = { pid_t.max }
        ex.pidUnder = { _, _ in nil }
        #expect(ex.execute(.hold(key: "shift"), mapping: nil).ok)
        #expect(ex.execute(click, mapping: map).error == "no_target_app")
        #expect(ex.held.isEmpty)
        #expect(poster.log.map(\.0.kind) == [.keyDown, .keyUp])
        #expect(poster.log.allSatisfy { $0.1 == .process(pid_t.max) })
    }

    @Test func aPrivateTargetCannotFallBackToOtherWindowsOrARelaunch() {
        let ex = Executor(mode: .background, targetApp: "Fake", poster: RecordingPoster())
        ex.boundTarget = { ProcessIdentity(pid: 123, startSec: 5, startUsec: 0) }
        ex.pidUnder = { _, _ in Issue.record("Private mode must not inspect other apps"); return 321 }
        ex.targetAlive = { _ in true }
        ex.windowUnder = { _, _ in nil }
        #expect(ex.targetPID(at: nil) == 123)
        #expect(ex.execute(click, mapping: map).error == "no_target_app")
        ex.targetAlive = { _ in false }
        #expect(ex.targetPID(at: nil) == nil)
        #expect(ex.execute(click, mapping: map).error == "no_target_app")
        #expect(ex.postedCount == 0)
    }

    @Test func axWalkDoesNotPickAControlBehindAnOverlappingSibling() {
        let children = [1: [2, 3], 2: [4], 3: [5]]
        func hit(_ roots: [Int], _ inside: Set<Int>) -> Int? {
            AXNode.deepestUnique(roots, matches: { inside.contains($0) }, children: { children[$0] ?? [] })
        }
        #expect(hit([1], [1, 2, 4]) == 4)
        #expect(hit([1], [1, 2, 3, 4]) == nil)
        #expect(hit([1, 7], [1, 7, 2]) == nil)
        #expect(hit([1], []) == nil)
    }

    @Test func onlySmallNamedSidebarItemsQualifyForExtraAXPressRoles() {
        let small = CGRect(x: 0, y: 0, width: 66, height: 52)
        let large = CGRect(x: 0, y: 0, width: 800, height: 620)
        for role in ["AXGroup", "AXCell", "AXRow", "AXStaticText", "AXImage"] {
            #expect(Executor.canPressAtPoint(role: role, frame: small, named: true))
            #expect(!Executor.canPressAtPoint(role: role, frame: large, named: true))
            #expect(!Executor.canPressAtPoint(role: role, frame: small, named: false))
        }
        for role in ["AXWindow", "AXApplication", "AXWebArea", "AXScrollArea"] {
            #expect(!Executor.canPressAtPoint(role: role, frame: small, named: true))
        }
        #expect(Executor.canPressAtPoint(role: "AXButton", frame: small, named: false))
    }

    @Test func anUncertainAXPressNeverFallsThroughToAnotherClick() {
        func outcome(_ result: AXError) -> ExecOutcome? {
            Executor.pressResult(result, at: 1, planned: [], cursor: .zero, summary: ["role": "AXGroup"])
        }
        #expect(outcome(.success)?.ok == true)
        #expect(outcome(.cannotComplete)?.error == "ax_press_unconfirmed")
        #expect(outcome(.failure)?.error == "ax_press_unconfirmed")
        #expect(outcome(.invalidUIElement)?.error == "stale_target")
        #expect(outcome(.actionUnsupported) == nil)
        #expect(outcome(.notImplemented) == nil)
    }
}
