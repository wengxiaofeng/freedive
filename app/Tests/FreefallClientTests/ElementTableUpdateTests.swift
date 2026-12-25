import Testing
@testable import FreefallClient
@testable import FreefallCore

struct ElementTableUpdateTests {
    @MainActor @Test func aChangeInCompletenessRequiresANewTableEvenWhenEveryVisibleEntryMatches() {
        let session = ClientSession(config: SessionConfig())
        var info = AXElementInfo(role: "AXButton", title: "Search", x: 5, y: 3, w: 30, h: 15)
        info.n = 1
        let snapshot = ElementSnapshot(role: "AXButton", name: "Search", frame: [5, 3, 30, 15], enabled: true, pid: 1)
        let row = ElementEntry(info: info, actionable: true, snapshot: snapshot, ref: AXNode.application(pid: 1))
        func update(_ seq: UInt32, truncated: Bool) -> AXElements {
            session.tableUpdate(seq: seq, size: [128, 96], entries: [row], truncated: truncated)
        }

        let complete = update(1, truncated: false)
        let capped = update(2, truncated: true)
        let same = update(3, truncated: true)
        let restored = update(4, truncated: false)
        #expect(complete.truncated == nil && complete.elements == [info])
        #expect(capped.table != complete.table && capped.truncated == true && capped.elements == [info])
        #expect(same.table == capped.table && same.unchanged == true && same.elements == nil)
        #expect(restored.table != capped.table && restored.truncated == nil && restored.elements == [info])
        #expect(update(5, truncated: false).unchanged == true)
    }
}
