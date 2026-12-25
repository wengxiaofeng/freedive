import Foundation
import Testing
import FreefallCore
@testable import FreefallApp

@Suite struct FollowUpTests {
    private let sample = String(repeating: "内容", count: 400) + " check tail"

    private func event(_ task: String = "2", state: String = "queued") -> TaskUpdated {
        TaskUpdated(taskID: task, state: state, title: "Watch #1 · follow-up", notes: ["[watch-followup]", sample])
    }

    @Test func reviewKeepsTheFullPreviewOutOfHistoryAndCommands() throws {
        var update = event()
        let item = try #require(WatchFollowUp.extract(from: &update, session: "session-a"))
        #expect(item.preview == sample && item.id == "session-a/2")
        #expect(item.decision(approved: true) == "/continue 2")
        #expect(item.decision(approved: false) == "/dismiss 2")
        #expect(update.notes == nil)
        var history: [TaskRecord] = []
        TaskBook.update(update, session: "session-a", mode: "guide", in: &history)
        let encoded = String(decoding: try JSONEncoder().encode(history), as: UTF8.self)
        #expect(!encoded.contains("check tail") && !encoded.contains("[watch-followup]"))
    }

    @Test func onlyQueuedTaggedTasksFromThisSessionCanShowApproval() {
        var normal = TaskUpdated(taskID: "3", state: "queued", title: "Normal", notes: ["kept"])
        #expect(WatchFollowUp.extract(from: &normal, session: "s") == nil)
        #expect(normal.notes == ["kept"])
        for var invalid in [event("0"), event("2\n/continue 3"), event(state: "stopped"), event(state: "active")] {
            #expect(WatchFollowUp.extract(from: &invalid, session: "s") == nil)
            #expect(invalid.notes == nil)
        }
        var orphan = event()
        #expect(WatchFollowUp.extract(from: &orphan, session: nil) == nil)
        #expect(orphan.notes == nil)
    }

    @Test func approvalAndDismissalAreSessionBound() {
        for decision in ["/continue 2", "/继续 #2", "/dismiss 98", "/取消 12", " /CONTINUE   #10 "] {
            #expect(WatchFollowUp.isDecision(decision))
        }
        #expect(!WatchFollowUp.isDecision("/continue my last task"))
        #expect(!WatchFollowUp.isDecision("tell me about /continue 2"))
    }

    @Test func submissionKeepsThePreviewUntilServerAcknowledgement() throws {
        var queue = WatchReviewQueue()
        var queued = event()
        queue.update(&queued, session: "a")
        let item = try #require(queue.items.first)
        let firstToken = queue.begin(item)
        let rejected = try #require(firstToken)
        let duplicate = queue.begin(item)
        #expect(queue.items == [item] && duplicate == nil)
        queue.retry(rejected)
        let secondToken = queue.begin(item)
        let second = try #require(secondToken)
        queue.retry(rejected) // an earlier timeout must not unlock this attempt
        #expect(queue.pending?.token == second)
        queue.retry(second)
        #expect(queue.items == [item] && queue.pending == nil)
        let finalToken = queue.begin(item)
        #expect(finalToken != nil)
        var update = event(state: "active")
        queue.update(&update, session: "b")
        #expect(queue.items == [item] && queue.pending != nil)
        queue.update(&update, session: "a")
        #expect(queue.items.isEmpty && queue.pending == nil && update.notes == nil)
    }
}
