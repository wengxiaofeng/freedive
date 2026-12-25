import Foundation
import FreefallClient
import FreefallCore
import Testing
@testable import FreefallApp

private func step(_ id: String, _ line: String) -> Step {
    Step(id: id, line: line, text: line, status: .done)
}

@Test func aRestartedBrainStartsANewRecordForTheSameTaskID() {
    var tasks: [TaskRecord] = []
    let first = Date(timeIntervalSince1970: 1000)
    TaskBook.update(TaskUpdated(taskID: "1", state: "active", title: "open Google Chrome"), session: "s_a", mode: "background", in: &tasks, now: first)
    TaskBook.record(step("c_000000000001", "press cmd+space"), session: "s_a", in: &tasks)
    TaskBook.update(TaskUpdated(taskID: "1", state: "done", title: "open Google Chrome"), session: "s_a", mode: "background", in: &tasks, now: first.addingTimeInterval(5))

    // The brain restarts: task "1" and command c_000000000001 again.
    let second = Date(timeIntervalSince1970: 2000)
    TaskBook.update(TaskUpdated(taskID: "1", state: "active", title: "search YouTube"), session: "s_b", mode: "drive", in: &tasks, now: second)
    TaskBook.record(step("c_000000000001", "click 10 10"), session: "s_b", in: &tasks)
    TaskBook.update(TaskUpdated(taskID: "1", state: "done", title: "search YouTube"), session: "s_b", mode: "drive", in: &tasks, now: second.addingTimeInterval(3))

    #expect(tasks.count == 2)
    let new = tasks[0], old = tasks[1]
    #expect(new.id != old.id)
    #expect(new.title == "search YouTube" && new.mode == "drive" && new.started == second)
    #expect(new.ended == second.addingTimeInterval(3))
    #expect(new.steps.map(\.line) == ["click 10 10"])
    #expect(old.title == "open Google Chrome" && old.mode == "background" && old.started == first)
    #expect(old.ended == first.addingTimeInterval(5))
    #expect(old.steps.map(\.line) == ["press cmd+space"])
}

@Test func stepsAndClocksIgnoreStaleRecordsFromHistory() {
    // An older record (raw task id, no run) left "active" when the app quit.
    var tasks = [TaskRecord(id: "1", title: "old", state: "active", started: Date(timeIntervalSince1970: 0), mode: "background",
                            steps: [step("c_000000000001", "press cmd+space")])]
    TaskBook.record(step("c_000000000001", "type x"), session: "s_b", in: &tasks)
    #expect(tasks[0].steps.map(\.line) == ["press cmd+space"])
    #expect(TaskBook.stepIndex(cmd: "c_000000000001", session: "s_b", in: tasks) == nil)

    TaskBook.update(TaskUpdated(taskID: "1", state: "active", title: "new"), session: "s_b", mode: "drive", in: &tasks)
    TaskBook.record(step("c_000000000001", "type x"), session: "s_b", in: &tasks)
    #expect(tasks.count == 2)
    #expect(tasks[0].steps.map(\.line) == ["type x"])
    #expect(tasks[1].steps.map(\.line) == ["press cmd+space"])
    #expect(TaskBook.stepIndex(cmd: "c_000000000001", session: "s_b", in: tasks)! == (0, 0))
}

@Test func olderHistoryFilesStillLoad() throws {
    let json = """
    [{"id":"2","title":"open Google Chrome","state":"done","started":700000000,"ended":700000010,"mode":"background","notes":[],
      "steps":[{"id":"c_000000000001","line":"press cmd+space","text":"Pressed cmd+space","status":"done","ok":true,"via":"pid-events"}]}]
    """
    let tasks = try JSONDecoder().decode([TaskRecord].self, from: Data(json.utf8))
    #expect(tasks.count == 1 && tasks[0].id == "2" && tasks[0].run == nil && tasks[0].steps.count == 1)
}

@Test(arguments: ["click 58 368", "click 23 367 right", "double 4 8", "press #3", "focus #2"])
func backgroundClickReceiptOnlyConfirmsDispatch(_ line: String) {
    let command = WireCommand(cmdID: "c1", line: line, mode: "background")
    var step = Step(command: command, outcome: ExecOutcome(ok: true, via: "pid-events"))
    step.app = 42  // Any window could have repainted.
    step.check = 150
    #expect(step.ok && step.status == .sent && step.via == "pid-events")
    #expect(step.text == (line.hasPrefix("double") ? "Double-click sent · unverified" : "Click sent · unverified"))
}

@Test func clickReceiptKeepsKeyboardAXAndSimulationDistinct() {
    let key = WireCommand(cmdID: "k", line: "press cmd+f")
    let shortcut = Step(command: key, outcome: ExecOutcome(ok: true, via: "pid-events"))
    #expect(shortcut.status == .done && shortcut.text == "Pressed cmd+f")
    let click = WireCommand(cmdID: "c", line: "click 58 368")
    let ax = Step(command: click, outcome: ExecOutcome(ok: true, via: "ax-press"))
    #expect(ax.status == .done && ax.text == "Clicked")
    let tab = Step(command: click, outcome: ExecOutcome(ok: true, via: "ax-tab", observed: ["tab_selected": "1"]))
    #expect(tab.status == .done && tab.text == "Tab selected")
    let ignored = Step(command: click, outcome: ExecOutcome(ok: false, error: "ax_press_unconfirmed", via: "ax-tab"))
    var restored = ignored.persisted
    restored.describeClick()
    #expect(!ignored.ok && ignored.status == .sent && restored == ignored)
    let uncertain = Step(command: click, outcome: ExecOutcome(ok: false, error: "ax_press_unconfirmed", via: "ax-press"))
    #expect(!uncertain.ok && uncertain.status == .sent && uncertain.text == "Press sent · unverified")
    var saved = uncertain.persisted
    #expect(saved.status == .failed)
    saved.describeClick()
    #expect(saved == uncertain)
    let simulated = Step(command: click, outcome: ExecOutcome(ok: true, via: "dry-run"))
    #expect(simulated.status == .done && simulated.text == "Simulated click")
}

@Test func failedClickRecordsOnlySafeDiagnostics() throws {
    let click = WireCommand(cmdID: "c", line: "click 58 368")
    let secret = "private-window-title"
    for (reason, label) in [("stale_target", "Target changed or expired"), ("no_target_app", "No target app found"),
                            ("off_target_window", "Outside the shared window"), ("unknown", "Action failed")] {
        var out = ExecOutcome(ok: false, error: reason + ": " + secret, via: "none", observed: ["title": secret])
        out.localNote = secret
        let step = Step(command: click, outcome: out)
        #expect(!step.ok && step.status == .failed && step.text == label)
        let task = TaskRecord(id: "1", title: "Click", state: "stopped", started: Date(), mode: "background", steps: [step])
        let data = try #require(HistoryStore.encoded([task], session: "s"))
        #expect(!String(decoding: data, as: UTF8.self).contains(secret))
        #expect(HistoryStore.decoded(data).first?.steps.first == step)
    }
}

@Test func oldHistorySeparatesClickDispatchFromSuccessAndFailure() throws {
    let json = """
    [{"id":"1","title":"Click","state":"stopped","started":700000000,"mode":"background","notes":[],
      "steps":[{"id":"a","line":"click 58 368","text":"Clicked","status":"done","ok":true,"via":"pid-events","app":42},
               {"id":"b","line":"click 23 367","text":"Clicked","status":"failed","ok":false,"via":"none"}]}]
    """
    let task = try #require(HistoryStore.decoded(Data(json.utf8)).first)
    #expect(!task.landed && task.steps.map(\.status) == [.sent, .failed])
    #expect(task.steps.map(\.text) == ["Click sent · unverified", "Action failed"])
    #expect(task.steps.first?.app == 42)
    let saved = try #require(HistoryStore.encoded([task], session: "s"))
    #expect(!String(decoding: saved, as: UTF8.self).contains("\"sent\""))
    #expect(HistoryStore.decoded(saved).first == task)
}

@Test func taskHistoryRetainsOnlyNewestFinishedRunsWithoutDroppingPendingRuns() {
    let start = Date(timeIntervalSince1970: 1000)
    var tasks = (1...200).map { number in
        TaskRecord(id: String(number), title: "Finished", state: "done", started: start, ended: start, mode: "guide")
    }
    tasks += [
        TaskRecord(id: "active", run: "test/active", title: "Active", state: "active", started: start, mode: "guide"),
        TaskRecord(id: "queued", run: "test/queued", title: "Queued", state: "queued", started: start, mode: "guide"),
    ]
    TaskBook.update(TaskUpdated(taskID: "new", state: "done", title: "New"), session: "test", mode: "guide", in: &tasks, now: start)
    #expect(tasks.count == 202)
    #expect(tasks.first?.title == "New")
    #expect(!tasks.contains { $0.id == "200" })
    #expect(tasks.suffix(2).map(\.id) == ["active", "queued"])

    TaskBook.update(TaskUpdated(taskID: "active", state: "done", title: "Active"), session: "test", mode: "guide", in: &tasks, now: start)
    #expect(tasks.count == 201)
    #expect(tasks.last?.id == "queued")
}

@Test func anUnfinishedRecordOfAnEarlierSessionCountsTowardTheHistoryLimit() {
    let start = Date(timeIntervalSince1970: 1000)
    // The app quit mid-task last time: that record stays "active" for good.
    let stale = TaskRecord(id: "stale", run: "old/1", title: "Interrupted", state: "active", started: start, mode: "guide")
    var tasks = [stale] + (1...199).map { number in
        TaskRecord(id: String(number), title: "Finished", state: "done", started: start, ended: start, mode: "guide")
    }
    TaskBook.update(TaskUpdated(taskID: "a", state: "done", title: "A"), session: "new", mode: "guide", in: &tasks, now: start)
    #expect(tasks.count == 200 && tasks.contains { $0.id == "stale" })
    TaskBook.update(TaskUpdated(taskID: "b", state: "active", title: "B"), session: "new", mode: "guide", in: &tasks, now: start)
    #expect(tasks.count == 201)  // this session's active run is outside the limit
    TaskBook.update(TaskUpdated(taskID: "c", state: "done", title: "C"), session: "new", mode: "guide", in: &tasks, now: start)
    #expect(tasks.count == 201 && tasks.contains { $0.title == "B" })
    #expect(!tasks.contains { $0.id == "199" })
    for n in 0..<200 {
        TaskBook.update(TaskUpdated(taskID: "d\(n)", state: "done", title: "D"), session: "new", mode: "guide", in: &tasks, now: start)
    }
    #expect(!tasks.contains { $0.id == "stale" })
    #expect(tasks.contains { $0.title == "B" && $0.state == "active" })
}

@Test func historyFileKeepsTypedTextOnlyAsItsLength() throws {
    // A password, a card number and plain text, typed by line and by element:
    // the saved bytes hold none of them, only their lengths.
    let values = ["hunter2-Secret", "4111 1111 1111 1111", "lunch at noon"]
    var steps = [Step(id: "c_1", line: "type \"\(values[0])\"", text: Step.words(for: "type \"\(values[0])\""), status: .done)]
    steps.append(Step(id: "c_2", line: "type #4 \"\(values[1])\"", text: Step.words(for: "type #4 \"\(values[1])\""), status: .done))
    steps.append(Step(id: "c_3", line: "type \"\(values[2])\"", text: Step.words(for: "type \"\(values[2])\""), status: .done))
    steps.append(step("c_4", "click 10 10"))
    #expect(steps[0].text.contains(values[0]))  // on screen while the app runs
    // The brain's notes arrive as written (a done summary quoting the password).
    let record = TaskRecord(id: "r", run: "s/1", title: "sign in", state: "done", started: Date(timeIntervalSince1970: 0),
                            mode: "background", notes: ["signed in with \(values[0])"], steps: steps)
    // The instant `type hello world`: the request is itself the typed value.
    let instant = TaskRecord(id: "i", run: "s/2", title: "type hello world", state: "done", started: Date(timeIntervalSince1970: 0),
                             mode: "background", notes: ["instant: type \"hello world\""],
                             steps: [Step(id: "c_5", line: "type \"hello world\"", text: "Typed \"hello world\"", status: .done)])
    let data = try #require(HistoryStore.encoded([record, instant], session: "s"))
    let saved = String(decoding: data, as: UTF8.self)
    for v in values + ["hello world"] { #expect(!saved.contains(v)) }
    let back = try JSONDecoder().decode([TaskRecord].self, from: data)
    #expect(back[0].steps.map(\.line) == ["type [typed 14 chars]", "type #4 [typed 19 chars]", "type [typed 13 chars]", "click 10 10"])
    #expect(back[0].steps.map(\.text).prefix(3) == ["Typed 14 chars", "Typed 19 chars", "Typed 13 chars"])
    #expect(back[0].notes == ["signed in with [typed 14 chars]"])
    #expect(back[0].title == "sign in" && !back[0].titleIsRedacted)
    #expect(back[1].title == "type [typed 11 chars]" && back[1].titleIsRedacted)  // Replay is off for it
}

@Test func aTitleThatOnlyMentionsATypedValueStaysAsAsked() throws {
    // The request is not itself typing: kept whole, so Replay runs it again.
    let title = "email Priya: lunch with Priya at noon is confirmed"
    let record = TaskRecord(id: "r", run: "s/1", title: title, state: "done", started: Date(timeIntervalSince1970: 0),
                            mode: "background", steps: [Step(id: "c_1", line: "type \"lunch with Priya at noon\"", text: "", status: .done)])
    let back = try JSONDecoder().decode([TaskRecord].self, from: try #require(HistoryStore.encoded([record], session: "s")))
    #expect(back[0].title == title && !back[0].titleIsRedacted)
}

@Test func browserSearchHistoryOmitsTheQueryAndCannotReplayARedactedTitle() {
    let line = #"open "https://www.baidu.com/s?wd=%E5%A4%A9%E6%B0%94""#
    var wire = WireCommand(cmdID: "c1", line: line, frameSeq: 1, mode: "background")
    wire.browser = .init(name: .chrome)
    for ok in [true, false] {
        let s = Step(command: wire, outcome: ExecOutcome(ok: ok, via: "workspace"))
        var tasks: [TaskRecord] = []
        let entry = TaskUpdated(taskID: "1", state: "active", title: "浏览器搜索（baidu，2 个字符）")
        TaskBook.update(entry, session: "s", mode: "background", in: &tasks)
        TaskBook.record(s, session: "s", in: &tasks)
        #expect(tasks[0].persisted.titleIsRedacted)
        #expect(tasks[0].persisted.steps[0].line == "open [browser URL]")
        #expect(!s.text.contains("wd="))
        #expect(s.ok == ok)
    }
}
