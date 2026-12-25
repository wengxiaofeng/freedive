import CoreGraphics
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

@Suite struct NativeTabTests {
    @Test func openedAppRequiresTheSameCommandProcessTaskAndFreshFrame() {
        let app = ProcessIdentity(pid: 123, startSec: 42, startUsec: 1)
        let reused = ProcessIdentity(pid: 123, startSec: 43, startUsec: 1)
        var launch = NativeTabs.Launch(commandID: "open_1", app: "飞书", process: app, postedAt: 10, expires: 15, speech: 3)
        func accepts(appName: String? = "飞书", label: String = "字节圈", id: String? = "open_1",
                     last: String? = "open_1", ts: Double? = 10.1, now: Double = 11,
                     speech: UInt64 = 3, bound: ProcessIdentity? = nil) -> Bool {
            let q = AXQuery(queryID: UUID().uuidString, app: appName, tabLabel: label, frameSeq: 2, openCmdID: id)
            return launch.bind(q, lastCommand: last, captured: ts, now: now, speech: speech, privateProcess: bound)
        }
        #expect(!accepts(appName: "其他应用"))
        #expect(!accepts(id: nil))
        #expect(!accepts(last: "another"))
        #expect(!accepts(ts: nil))
        #expect(!accepts(ts: 10))
        #expect(!accepts(now: 15))
        #expect(!accepts(speech: 4))
        #expect(!accepts(bound: reused))
        #expect(launch.label == nil)
        #expect(accepts())
        #expect(accepts(ts: 11.2, now: 12, bound: app))
        #expect(!accepts(label: "工作台"))
    }

    @Test func onlyVisibleWindowOwnersOnTheSharedDisplayAreCandidates() {
        let display = CGRect(x: 0, y: 0, width: 1280, height: 800)
        func row(_ pid: pid_t, _ rect: CGRect, shared: Bool = true) -> [String: Any] {
            [kCGWindowOwnerPID as String: pid, kCGWindowLayer as String: 0,
             kCGWindowBounds as String: rect.dictionaryRepresentation, kCGWindowSharingState as String: shared ? 1 : 0]
        }
        let other = row(9, display.offsetBy(dx: 1280, dy: 0))
        let side = row(2, CGRect(x: 100, y: 0, width: 1180, height: 800))
        let excluded = row(3, CGRect(x: 0, y: 0, width: 60, height: 800), shared: false)
        let rows = [other, row(1, display), side, side, excluded, row(4, display), row(5, display)]
        #expect(NativeTabs.visiblePIDs(in: rows, display: display, own: 1) == [2, 4])
        #expect(NativeTabs.visiblePIDs(in: [row(2, display)] + rows, display: display, own: 1) == [2])
        #expect(NativeTabs.sameWindow(display, display.offsetBy(dx: 0.5, dy: 0.5)))
        #expect(!NativeTabs.sameWindow(display, display.offsetBy(dx: 25, dy: 0)))
        #expect(!NativeTabs.sameWindow(display, display.insetBy(dx: 50, dy: 10)))
    }

    @Test func ordinaryFormFieldsAreNotTabs() {
        #expect(NativeTabs.isTab(role: "AXRadioButton", subrole: "", parentRole: "AXTabGroup"))
        #expect(NativeTabs.isTab(role: "AXRadioButton", subrole: "AXTabButton", parentRole: "AXGroup"))
        #expect(NativeTabs.isTab(role: "AXTab", subrole: "", parentRole: "AXWindow"))
        #expect(!NativeTabs.isTab(role: "AXRadioButton", subrole: "", parentRole: "AXRadioGroup"))
        #expect(!NativeTabs.isTab(role: "AXRadioButton", subrole: "", parentRole: "AXGroup"))
        #expect(!NativeTabs.isTab(role: "AXButton", subrole: "", parentRole: "AXTabGroup"))
        #expect(!NativeTabs.isTab(role: "AXTextField", subrole: "AXSecureTextField", parentRole: "AXTabGroup"))
        #expect(NativeTabs.selection(value: "0", selected: nil) == false)
        #expect(NativeTabs.selection(value: "1", selected: nil) == true)
        #expect(NativeTabs.selection(value: nil, selected: true) == true)
        #expect(NativeTabs.selection(value: "unknown", selected: nil) == nil)
    }

    @Test func clickNeedsTheExactGrantAndPoint() throws {
        let el = AXElementInfo(role: "AXTab", label: "字节圈", value: "0", x: 8, y: 340, w: 65, h: 55)
        let raw = #"{"cmd_id":"c","line":"click 40 367","frame_seq":7,"mode":"background","tab_query_id":"ax_1","target":{"x":40,"y":367,"display":1}}"#
        let wire = try JSONDecoder().decode(WireCommand.self, from: Data(raw.utf8))
        func accepts(_ cmd: WireCommand, _ action: Command) -> Bool {
            NativeTabs.accepts(cmd, action, id: "ax_1", element: el)
        }
        let action = Command.click(x: 40, y: 367, button: .left, count: 1)
        #expect(accepts(wire, action))
        #expect(!accepts(wire, .click(x: 40, y: 367, button: .right, count: 1)))
        #expect(!accepts(wire, .click(x: 40, y: 367, button: .left, count: 2)))
        #expect(!accepts(wire, .click(x: 38, y: 367, button: .left, count: 1)))
        #expect(!accepts(wire, .move(x: 40, y: 367)))
        var changed = wire
        changed.tab_query_id = "expired"
        #expect(!accepts(changed, action))
        changed = wire
        changed.mode = "drive"
        #expect(!accepts(changed, action))
        changed = wire
        changed.target?.x = 1
        #expect(!accepts(changed, action))
    }

    @Test func selectionIsReadBackAndNeverReplayed() {
        var count = 0, samples = 0
        let out = NativeTabs.verify(allowed: { true }, selected: {
            samples += 1
            return samples == 4
        }, press: { count += 1 }, pause: {})
        #expect(out.ok && out.via == "ax-tab" && out.observed["tab_selected"] == "1")
        #expect(count == 1 && samples == 4)
        let ignored = NativeTabs.verify(allowed: { true }, selected: { false }, press: { count += 1 }, pause: {})
        #expect(count == 2 && !ignored.ok && ignored.error == "ax_press_unconfirmed" && ignored.observed.isEmpty)
        let lost = NativeTabs.verify(allowed: { true }, selected: { nil }, press: { count += 1 }, pause: {})
        #expect(!lost.ok && count == 2)
        let stopped = NativeTabs.verify(allowed: { false }, selected: { false }, press: { count += 1 }, pause: {})
        #expect(!stopped.ok && count == 2)
        let already = NativeTabs.verify(allowed: { true }, selected: { true }, press: { count += 1 }, pause: {})
        #expect(already.ok && count == 2)
    }

    @Test @MainActor func onlyAnOwnedLocalCaptureAdvertisesTabs() {
        var cfg = SessionConfig()
        func supports() -> Bool {
            let caps = ClientSession(config: cfg).capabilities
            #expect(caps.contains("ax.tab") == caps.contains("ax.tab.open"))
            return caps.contains("ax.tab")
        }
        #expect(!supports())
        cfg.ownerToken = "local"
        #expect(supports())
        cfg.mode = .dryRun
        #expect(!supports())
        cfg.mode = .background
        cfg.captureEnabled = false
        #expect(!supports())
        cfg.captureEnabled = true
        cfg.blankFrames = true
        #expect(!supports())
        cfg.blankFrames = false
        cfg.capture.hidePasswordManagers = false
        #expect(!supports())
        cfg.capture.hidePasswordManagers = true
        cfg.brainURL = URL(string: "wss://example.org/v1/session")!
        #expect(!supports())
    }

    @Test @MainActor func unboundTabCommandCannotFallBackToCoordinates() {
        let s = ClientSession(config: SessionConfig())
        var received: [ExecOutcome] = []
        s.events.commandDone = { _, out in received.append(out) }
        s.queue = [WireCommand(cmdID: "old", line: "click 40 367", frameSeq: 7, mode: "background", tabQueryID: "ax_old")]
        s.pump()
        #expect(received.first?.error == "stale_target")
        #expect(s.executor.postedCount == 0)
    }

    @Test @MainActor func sidebarMotionDuringLookupNeedsANewFrameBeforeTheGrant() {
        let session = ClientSession(config: SessionConfig())
        let display = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1280, heightPt: 800, scale: 1)
        let tab = AXElementInfo(role: "AXTab", label: "字节圈", value: "0", x: 8, y: 340, w: 65, h: 55)
        func frame(_ seq: UInt32, _ changed: [Int]) {
            session.recordFrame(CapturedFrame(jpeg: Data(), seq: seq, ts: 0, width: 1280, height: 800,
                                              display: display, changedRect: changed))
        }
        frame(1, [])
        frame(2, [900, 200, 50, 50])
        #expect(session.tabTargetCurrent(tab, seq: 1))
        frame(3, [30, 354, 20, 30])
        #expect(!session.tabTargetCurrent(tab, seq: 1))
        #expect(session.tabTargetCurrent(tab, seq: 3))
        #expect(session.executor.postedCount == 0)
    }
}
