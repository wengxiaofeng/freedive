import Foundation
import FreefallCore
import Testing
@testable import FreefallClient

struct PanelDirectoryTests {
    @Test func confirmationHitStaysInsideItsOwnSheet() {
        #expect(AXNode.refinesHit("AXSheet"))
        #expect(!AXNode.refinesHit("AXButton"))
        let children = ["document": ["lower-button", "sheet"], "sheet": ["label", "upper-button"]]
        let hits = Set(["document", "lower-button", "sheet", "upper-button"])
        let answer = AXNode.deepestUnique(["sheet"], matches: hits.contains, children: { children[$0] ?? [] })
        #expect(answer == "upper-button")
    }

    @Test func sidebarMustBeAFullHeightEdgeColumn() {
        let sheet = CGRect(x: 10, y: 40, width: 700, height: 400)
        let scroll = CGRect(x: 10, y: 40, width: 130, height: 400)
        #expect(PanelDirectory.sidebar(scroll, in: sheet))
        #expect(!PanelDirectory.sidebar(sheet, in: sheet))
        #expect(!PanelDirectory.sidebar(scroll.offsetBy(dx: 25, dy: 0), in: sheet))
        #expect(!PanelDirectory.sidebar(scroll.insetBy(dx: 0, dy: 15), in: sheet))
    }

    @Test func bothFormsOfDoubleClickUseTheDirectoryHandler() {
        #expect(PanelDirectory.accepts(.double(x: 1, y: 2)))
        #expect(PanelDirectory.accepts(.click(x: 1, y: 2, button: .left, count: 2)))
        #expect(PanelDirectory.accepts(.click(x: 1, y: 2, button: .left, count: 1)))
        #expect(!PanelDirectory.accepts(.click(x: 1, y: 2, button: .right, count: 1)))
        #expect(!PanelDirectory.accepts(.click(x: 1, y: 2, button: .left, count: 3)))
    }

    @Test func columnGutterBelongsToOneVisibleRowOnly() {
        let row = CGRect(x: 18, y: 50, width: 150, height: 20)
        let column = CGRect(x: 8, y: 10, width: 180, height: 140)
        func hit(_ x: Int, _ y: Int) -> Bool {
            PanelDirectory.rowContains(CGPoint(x: x, y: y), row: row, column: column)
        }
        #expect(hit(10, 51))
        #expect(hit(75, 62))
        #expect(hit(185, 61))
        #expect(!hit(188, 61))
        #expect(!hit(185, 49))
        #expect(!hit(185, 70))
    }

    @Test func onlyLocalFolderURLs() {
        #expect(PanelDirectory.directory(URL(string: "file:///Example/folder/")))
        #expect(!PanelDirectory.directory(nil))
        #expect(!PanelDirectory.directory(URL(string: "file:///Example/file.txt")))
        #expect(!PanelDirectory.directory(URL(string: "file:///Example/Document.bundle/"), isPackage: { _ in true }))
        #expect(!PanelDirectory.directory(URL(string: "file://remote/dir/")))
        #expect(!PanelDirectory.directory(URL(string: "https://example.org/")))
    }

    @Test func aHighlightedAncestorIsNotTheCurrentLocation() {
        var atDestination = false
        let folder = PanelDirectory(current: { true }, perform: {}, selected: { true },
                                    locationMatches: { atDestination })
        #expect(!folder.open(allowed: { true }, pause: {}))
        atDestination = true
        #expect(folder.open(allowed: { true }, pause: {}))
    }

    @Test func allowLateSelectionWithoutRepeatingTheOpen() {
        var opens = 0, waits = 0
        let folder = PanelDirectory(current: { true }, perform: { opens += 1 }, selected: { waits == 2 })
        #expect(folder.open(allowed: { true }, pause: { waits += 1 }))
        #expect(opens == 1)
        #expect(waits == 2)
    }

    @Test func staleAndUnconfirmedActionsAreNotSuccesses() {
        var opens = 0
        var valid = false
        let folder = PanelDirectory(current: { valid }, perform: { opens += 1 }, selected: { false })
        #expect(!folder.open(allowed: { true }, pause: {}))
        valid = true
        #expect(!folder.open(allowed: { false }, pause: {}))
        #expect(opens == 0)
        #expect(!folder.open(allowed: { true }, pause: {}))
        #expect(opens == 1)
    }

    @Test func stopCheckingWhenAccessChanges() {
        var allowed = true
        var reads = 0
        let folder = PanelDirectory(current: { true }, perform: { allowed = false },
                                    selected: { reads += 1; return true })
        #expect(!folder.open(allowed: { allowed }, pause: {}))
        #expect(reads == 1) // pre-action snapshot only
    }
}
