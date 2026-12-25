import ApplicationServices
import Foundation
import Testing
@testable import FreefallClient

@Suite struct FinderRenameTests {
    @Test func revokedInputCannotResumeOrAcceptAnInFlightRead() {
        var reads = 0
        var allowed = false
        let denied = FinderRename.poll(allowed: { allowed }) { reads += 1; return true }
        #expect(denied == .revoked && reads == 0)
        allowed = true
        let interrupted = FinderRename.poll(allowed: { allowed }) {
            reads += 1
            allowed = false
            return true
        }
        #expect(interrupted == .revoked && reads == 1)
        #expect(FinderRename.poll(timeout: 0, allowed: { true }, test: { false }) == .timedOut)
        #expect(FinderRename.poll(allowed: { true }, test: { true }) == .confirmed)
    }

    @Test func onlyAnEnabledNonsecureApplicationEditorQualifies() {
        let editor = AXUIElementCreateApplication(110001)
        let parent = AXUIElementCreateApplication(110002)
        var subrole = "AXStandardTextField", owner = "AXApplication"
        var enabled = true, missing = false, reads = 0
        func check() -> Bool {
            FinderRename.isEditor(editor) { node, keys in
                reads += 1
                #expect(!keys.contains(kAXValueAttribute))
                if missing { return nil }
                if node == parent { return [owner as NSString] }
                #expect(node == editor && keys.count == 4)
                return ["AXTextField" as NSString, subrole as NSString, enabled as NSNumber, parent]
            }
        }
        #expect(check())
        #expect(reads == 2)
        subrole = "AXSecureTextField"
        #expect(!check())
        subrole = "AXStandardTextField"
        enabled = false
        #expect(!check())
        enabled = true
        owner = "AXCell"
        #expect(!check())
        owner = "AXApplication"
        missing = true
        #expect(!check())
    }

    @Test func preservesTheUnselectedExtensionExactlyOnce() {
        let stem = NSRange(location: 0, length: 8)
        #expect(FinderRename.replacement(original: "IMG_0412.jpg", range: stem, text: "trip-1") == "trip-1.jpg")
        #expect(FinderRename.replacement(original: "IMG_0412.jpg", range: stem, text: "trip-1.jpg") == "trip-1.jpg")
        #expect(FinderRename.replacement(original: "🏔山.png", range: NSRange(location: 0, length: 3),
                                         text: "Trip") == "Trip.png")
    }

    @Test func onlyAnIdenticalVerifiedPendingNameCanSkipTheSecondInsertion() {
        func change(_ current: String?, _ pending: String?) -> FinderRename.Edit? {
            FinderRename.edit(original: "old.png", current: current, pending: pending, desired: "new.png")
        }
        #expect(change("old.png", nil) == .insert)
        #expect(change("new.png", "new.png") == .alreadyApplied)
        #expect(change("new.png", nil) == nil)
        #expect(change("old.png", "new.png") == nil)
        #expect(change("new.png", "other.png") == nil)
        #expect(change(nil, "new.png") == nil)
    }

    @Test func rejectsPartialOrInvalidNames() {
        let value = "IMG_0412.jpg"
        for size in [0, 3, 14] {
            #expect(FinderRename.replacement(original: value, range: NSRange(location: 0, length: size), text: "x") == nil)
        }
        for name in ["", ".", "..", "/tmp", "a:b", "new\nname"] {
            #expect(FinderRename.replacement(original: value, range: NSRange(location: 0, length: 8), text: name) == nil)
        }
    }
}
