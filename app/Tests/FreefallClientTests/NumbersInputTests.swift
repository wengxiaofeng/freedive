import ApplicationServices
import Foundation
import Testing
@testable import FreefallClient
import FreefallCore

@Suite struct NumbersInputTests {
    private static let process = ProcessIdentity(pid: .max, startSec: 11, startUsec: 7)

    private func executor(_ poster: EventPoster) -> Executor {
        let ex = Executor(mode: .background, poster: poster)
        ex.boundTarget = { Self.process }
        ex.targetAlive = { $0 == Self.process }
        ex.typesIntoSecureField = { false }
        ex.numbersTarget = { _ in .grid(Self.process, current: { true }) }
        return ex
    }

    @Test func unknownScrollAreasDoNotQualifyAsWorksheets() {
        #expect(NumbersInput.matchesCanvas(childRoles: ["AXScrollBar", "AXScrollBar"]))
        #expect(!NumbersInput.matchesCanvas(childRoles: []))
        #expect(!NumbersInput.matchesCanvas(childRoles: ["AXScrollBar", "AXTextArea"]))
        #expect(!NumbersInput.matchesCanvas(childRoles: ["AXScrollBar", "AXScrollBar", "AXOutline"]))
    }

    /// Synthetic AX references only. No accessibility permission or app required.
    private final class Sheet {
        let app = AXUIElementCreateApplication(201001)
        let window = AXUIElementCreateApplication(201002)
        let area = AXUIElementCreateApplication(201003)
        let inner = AXUIElementCreateApplication(201004)
        let outer = AXUIElementCreateApplication(201005)
        let horizontal = AXUIElementCreateApplication(201006)
        let vertical = AXUIElementCreateApplication(201007)
        let cell = AXUIElementCreateApplication(201008)
        let other = AXUIElementCreateApplication(201009)
        var role = "AXScrollArea"
        var sheet = false, secure = false, switched = false, interrupted = false
        var selected = 1
        var calls = 0, appReads = 0

        func check() -> NumbersInput.Focus {
            calls = 0
            appReads = 0
            return NumbersInput.Probe(app: app, read: read).check()
        }

        private func read(_ node: AXUIElement, _ names: [String]) -> [AnyObject]? {
            calls += 1
            let data: [String: Any]
            switch node {
            case app:
                appReads += 1
                let focus = role == "AXCell" ? cell : area
                data = ["AXFocusedUIElement": switched && appReads > 1 ? other : focus,
                        "AXFocusedWindow": window, "AXMainWindow": window]
            case window:
                data = ["AXRole": "AXWindow", "AXSubrole": "AXStandardWindow", "AXModal": false,
                        "AXSheets": sheet ? [other] : []]
            case area:
                data = ["AXRole": role == "AXCell" ? "AXTable" : role, "AXEnabled": true,
                        "AXSubrole": secure ? "AXSecureTextField" : "",
                        "AXParent": inner, "AXChildren": [horizontal, vertical],
                        "AXWindow": window, "AXSelectedCells": Array([cell, other].prefix(selected))]
            case cell: data = ["AXRole": "AXCell", "AXParent": area]
            case inner: data = ["AXRole": "AXSplitGroup", "AXParent": outer]
            case outer: data = ["AXRole": "AXSplitGroup", "AXParent": window]
            case horizontal, vertical:
                if interrupted { return nil }
                data = ["AXRole": "AXScrollBar"]
            default: return nil
            }
            return names.map { (data[$0] ?? NSNull()) as AnyObject }
        }
    }

    @Test func batchedChecksAreBoundToBothEndsOfAnUninterruptedFocusRead() {
        let f = Sheet()
        #expect(f.check() == .grid(window: f.window, canvas: f.area))
        #expect(f.calls == 9 && f.appReads == 2)
        f.switched = true
        #expect(f.check() == .unavailable)
        f.switched = false
        f.interrupted = true
        #expect(f.check() == .unavailable)
        f.interrupted = false
        f.sheet = true
        #expect(f.check() == .unavailable)
        f.sheet = false
        f.role = "AXTextField"
        #expect(f.check() == .ordinary)
        f.secure = true
        #expect(f.check() == .unavailable)
    }

    @Test func tableInputRequiresOneSelectedCellOnEveryRead() {
        let f = Sheet()
        for role in ["AXTable", "AXCell"] {
            f.role = role
            f.selected = 1
            #expect(f.check() == .grid(window: f.window, canvas: f.area))
            f.selected = 2
            #expect(f.check() == .unavailable)
            f.selected = 0
            #expect(f.check() == .unavailable)
        }
    }

    @Test func onlyNumbersBundleIDsMatch() {
        #expect(NumbersInput.isNumbers("com.apple.iWork.Numbers"))
        #expect(NumbersInput.isNumbers("com.apple.Numbers"))
        #expect(!NumbersInput.isNumbers("org.example.Numbers"))
        #expect(!NumbersInput.isNumbers("com.apple.Numbers.helper"))
        #expect(!NumbersInput.isNumbers(nil))
    }

    @Test func rectangularTSVCommitsEachCellAndReturnsToFirstColumnWithoutSkippingHeaders() {
        let poster = RecordingPoster()
        let ex = executor(poster)
        let out = ex.execute(.type(text: "分类\t成本\t变化\r\n苹果\t17\t-2.5\r\n"), mapping: nil)
        #expect(out.ok && out.via == "pid-events" && out.postedAt != nil)
        #expect(out.observed["rows"] == "2" && out.observed["columns"] == "3")
        #expect(poster.log.allSatisfy { $0.1 == .process(Self.process.pid) })
        let events = poster.log.map { $0.0 }
        #expect(events == out.planned)
        let content = events.compactMap { $0.kind == .keyDown ? $0.key : $0.text }
        #expect(content == ["分类", "right", "成本", "right", "变化", "down", "left", "left",
                            "苹果", "right", "17", "right", "-2.5", "left"])
        #expect(events.filter { $0.kind == .keyUp }.count == 8)
        #expect(ex.held.isEmpty)
    }

    @Test func blankCellsAreSkippedAndUnicodeChunksStayInsideCells() throws {
        let long = String(repeating: "🍎", count: 15)
        let events = try NumbersInput("\t\(long)\r+4\t").plan()
        let words = events.compactMap(\.text)
        #expect(words.allSatisfy { $0.utf16.count <= EventPlanner.typeChunk })
        #expect(words.joined() == long + "+4")
        #expect(events.filter { $0.kind == .keyDown }.compactMap(\.key) == ["right", "down", "left", "right"])
    }

    @Test func invalidOrUnsafeLastCellRefusesWholeBlockEvenWithConfirmation() {
        let poster = RecordingPoster()
        let ex = executor(poster)
        for formula in ["=1+1", "  +SUM(A1)", "-2+3", "@A1", "＝A1", "−A1", "=\u{301}A1"] {
            let out = ex.execute(.type(text: "x\ty\n1\t\(formula)"), mapping: nil, confirmed: true)
            #expect(out.error == "spreadsheet_formula_refused")
        }
        for invalid in ["x\ty\nz", "x\ty\n\n", "x\ty\u{2028}z", "x\t\u{0}", "\t", "x\ta" + String(repeating: "\u{301}", count: 22)] {
            let out = ex.execute(.type(text: invalid), mapping: nil)
            #expect(out.error == "spreadsheet_invalid_tsv")
        }
        let large = String(repeating: "a\tb\n", count: 65)
        #expect(ex.execute(.type(text: large), mapping: nil).error == "spreadsheet_block_too_large")
        #expect(poster.log.isEmpty)
    }

    @Test func normalTextRetainsTabsAndMultiLineTextIsNeverReinterpreted() {
        let poster = RecordingPoster()
        let ex = executor(poster)
        ex.preferAX = false
        ex.numbersTarget = { _ in .ordinary }
        let literal = "a\tb\n1\t=1+2"
        #expect(ex.execute(.type(text: literal), mapping: nil).ok)
        ex.numbersTarget = { _ in .unavailable }
        #expect(ex.execute(.type(text: "a\nb"), mapping: nil).ok)
        #expect(poster.log.map { $0.0.text } == [literal, "a\nb"])
        #expect(ex.execute(.type(text: literal), mapping: nil).error == "spreadsheet_target_unavailable")
        #expect(poster.log.count == 2)
    }

    @Test func existingSecureFieldAndHeldModifierChecksRemainInForce() {
        let poster = RecordingPoster()
        let ex = executor(poster)
        ex.typesIntoSecureField = { true }
        #expect(ex.execute(.type(text: "a\tb"), mapping: nil).error == "secure_field")
        #expect(poster.log.isEmpty)
        ex.typesIntoSecureField = { false }
        #expect(ex.execute(.hold(key: "shift"), mapping: nil).ok)
        #expect(ex.execute(.type(text: "a\tb"), mapping: nil).error == "spreadsheet_held_input")
        ex.releaseAll()
        #expect(poster.log.map { $0.0.kind } == [.keyDown, .keyUp])
    }

    @Test func lossOfSelectionOrReusedPIDStopsBeforePosting() {
        let poster = RecordingPoster()
        let ex = executor(poster)
        ex.numbersTarget = { _ in .grid(Self.process, current: { false }) }
        #expect(ex.execute(.type(text: "a\tb"), mapping: nil).error == "stale_target")
        let other = ProcessIdentity(pid: Self.process.pid, startSec: 15, startUsec: 9)
        ex.numbersTarget = { _ in .grid(other, current: { true }) }
        ex.targetAlive = { _ in true }
        #expect(ex.execute(.type(text: "a\tb"), mapping: nil).error == "stale_target")
        #expect(poster.log.isEmpty)
    }

    @Test func changedFocusAfterOneCellStopsWithoutRawTSVRetry() {
        let poster = RecordingPoster()
        let ex = executor(poster)
        ex.numbersTarget = { _ in .grid(Self.process, current: { poster.log.isEmpty }) }
        let out = ex.execute(.type(text: "a\tb"), mapping: nil)
        #expect(!out.ok && out.error == "spreadsheet_partial_input" && out.postedAt != nil)
        #expect(poster.log.compactMap { $0.0.text } == ["a"])
        #expect(ex.postedCount == 1)
    }

    @Test func focusIsRecheckedAfterPreparingEachNativeEvent() {
        final class Poster: EventPoster {
            var focused = true
            var delivered = false
            func post(_ e: OSEvent, to target: PostTarget) { delivered = true }
            func post(_ e: OSEvent, to target: PostTarget, validating: () throws -> Void) throws {
                focused = false
                try validating()
                post(e, to: target)
            }
        }
        let poster = Poster()
        let ex = executor(poster)
        ex.numbersTarget = { _ in .grid(Self.process, current: { poster.focused }) }
        let out = ex.execute(.type(text: "a\tb"), mapping: nil)
        #expect(out.error == "stale_target" && !poster.delivered)
    }

    @Test func aRecoverableGapResumesAtThePendingEventWithoutReplayingACell() {
        let poster = RecordingPoster()
        let ex = executor(poster)
        ex.frontmostPID = { Self.process.pid }
        var restored = 0
        ex.numbersTarget = { _ in
            .grid(Self.process, current: { poster.log.isEmpty || restored == 1 }, restore: { allowed in
                guard allowed() else { return false }
                restored += 1
                return true
            })
        }
        let out = ex.execute(.type(text: "a\tb"), mapping: nil)
        #expect(out.ok && restored == 1)
        #expect(poster.log.compactMap { $0.0.text } == ["a", "b"])
    }

    @Test func neverStealsFocusOrTrustsAReportedRestoreWithoutRechecking() {
        for other in [true, false] {
            let poster = RecordingPoster()
            let ex = executor(poster)
            ex.frontmostPID = { other ? 99 : Self.process.pid }
            var attempts = 0
            ex.numbersTarget = { _ in
                .grid(Self.process, current: { false }, restore: { _ in attempts += 1; return true })
            }
            let out = ex.execute(.type(text: "a\tb"), mapping: nil)
            #expect(!out.ok && poster.log.isEmpty)
            #expect(attempts == (other ? 0 : 1))
        }
    }

    @Test func cancellationDuringArrowReleasesTheKeyWithoutReplaying() {
        let poster = RecordingPoster()
        let ex = executor(poster)
        let out = ex.guardedInput(allowed: { !poster.log.contains { $0.0.kind == .keyDown } }) {
            ex.execute(.type(text: "a\tb"), mapping: nil)
        }
        #expect(out.error == "spreadsheet_partial_input")
        let events = poster.log.map { $0.0 }.filter { $0.kind != .sleep }
        #expect(events.map(\.kind) == [.unicode, .keyDown, .keyUp])
        #expect(events.compactMap(\.key) == ["right", "right"])
        #expect(ex.held.isEmpty)
    }
}
