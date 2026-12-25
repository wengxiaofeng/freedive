import Foundation
import Testing
@testable import FreefallClient
import FreefallCore

@Suite struct ShortcutCatalogTests {
    @Test func exportsOnlyKnownMenuLabelsWithoutChangingLocalBindings() throws {
        let common = ["cmd+option+s": "保存", "cmd+shift+g": "查找上一个", "cmd+shift+f": "Go to Folder"]
        let labels = common.merging(["cmd+z": "Undo typing John", "cmd+1": "Notes.txt", "cmd+c": "Copy “private”",
                                     "cmd+shift+t": "Reopen Private Document", "cmd+g": "Save\nNew"]) { _, b in b }
        let publicItems = ShortcutCatalog.shareable(labels)
        #expect(publicItems == common)
        let reply = AXResult(queryID: "a", app: nil, elements: [], shortcuts: publicItems)
        let encoded = try JSONEncoder().encode(reply)
        #expect(try JSONDecoder().decode(AXResult.self, from: encoded).shortcuts == common)
    }
}
