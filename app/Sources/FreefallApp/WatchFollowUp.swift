import Foundation
import FreefallClient
import FreefallCore

/// The optional second note is for immediate review by the user. Strip it
/// before task bookkeeping, even if the event cannot be used for approval.
struct WatchFollowUp: Identifiable, Equatable {
    let session: String
    let taskID: String
    let preview: String
    let receivedAt = BuddyModel.now
    var id: String { TaskBook.run(session: session, task: taskID) }

    static func extract(from task: inout TaskUpdated, session: String?) -> Self? {
        guard let notes = task.notes, notes.first == "[watch-followup]" else { return nil }
        task.notes = nil
        guard task.state == "queued", let session, !session.isEmpty, notes.count == 2,
              (1...20).contains(task.task_id.utf8.count), task.task_id.first != "0",
              task.task_id.utf8.allSatisfy({ (48...57).contains($0) }),
              !notes[1].trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
        return Self(session: session, taskID: task.task_id, preview: notes[1])
    }

    static func isDecision(_ text: String) -> Bool {
        text.trimmingCharacters(in: .whitespacesAndNewlines)
            .range(of: #"^/(continue|继续|dismiss|取消)\s+#?[0-9]{1,20}$"#,
                   options: [.regularExpression, .caseInsensitive]) != nil
    }

    func decision(approved: Bool) -> String {
        (approved ? "/continue " : "/dismiss ") + taskID
    }
}

/// Sending a decision does not settle it. The server may still reject
/// the attempt, e.g. if a new task started while the card was open.
struct WatchReviewQueue {
    private(set) var items: [WatchFollowUp] = []
    private(set) var pending: (id: String, token: UUID)?

    mutating func begin(_ item: WatchFollowUp) -> UUID? {
        guard pending == nil, items.contains(item) else { return nil }
        let token = UUID()
        pending = (item.id, token)
        return token
    }

    mutating func retry(_ token: UUID) {
        if pending?.token == token { pending = nil }
    }

    mutating func update(_ task: inout TaskUpdated, session: String?) {
        let item = WatchFollowUp.extract(from: &task, session: session)
        let id = TaskBook.run(session: session, task: task.task_id)
        if pending?.id == id { pending = nil }
        if task.state != "queued" {
            items.removeAll { $0.id == id }
        } else if let item {
            items.removeAll { $0.id == id }
            items.append(item)
        }
    }
}
