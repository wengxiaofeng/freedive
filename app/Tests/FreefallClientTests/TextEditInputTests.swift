import Foundation
import Testing
@testable import FreefallClient
import FreefallCore

@Suite struct TextEditInputTests {
    private let process = ProcessIdentity(pid: .max, startSec: 20, startUsec: 8)

    private func executor(_ poster: RecordingPoster) -> Executor {
        let ex = Executor(mode: .background, poster: poster)
        let target = process
        ex.boundTarget = { target }
        ex.targetAlive = { $0 == target }
        ex.typesIntoSecureField = { false }
        ex.textEditTarget = { _, _ in .document(target, current: { true }, matches: { inserted in
            inserted == poster.log.compactMap { $0.0.text }.joined()
        }) }
        return ex
    }

    @Test func documentUsesUnicodeEventsToOneProcess() {
        let poster = RecordingPoster()
        let ex = executor(poster)
        let html = "<h1>鱼类</h1>\n<ul><li>水</li></ul>"
        let result = ex.execute(.type(text: html), mapping: nil)
        #expect(result.ok && result.via == "pid-events")
        #expect(poster.log.count > 1)
        #expect(poster.log.allSatisfy { $0.1 == .process(process.pid) && $0.0.kind == .unicode })
        #expect(poster.log.compactMap { $0.0.text }.joined() == html)
    }

    @Test func lineBreakAtChunkBoundaryDoesNotConsumeFollowingText() throws {
        let head = String(repeating: "x", count: EventPlanner.typeChunk)
        let text = head + "\n<h1>Fish facts</h1>\r\n\t正文" + head + " end"
        let parts = try TextEditInput.plan(text).compactMap(\.text)
        #expect(parts.joined() == text.replacingOccurrences(of: "\r\n", with: "\n"))
        #expect(parts[1] == "\n")
        #expect(parts.allSatisfy { $0.utf16.count <= EventPlanner.typeChunk })
        #expect(parts.filter { $0.contains("\n") || $0.contains("\t") } == ["\n", "\n", "\t"])
    }

    @Test func switchingDocumentsDuringInputNeverReplaysOrAppends() {
        let poster = RecordingPoster()
        let ex = executor(poster)
        let target = process
        ex.textEditTarget = { _, _ in .document(target, current: { poster.log.isEmpty }, matches: { _ in true }) }
        let result = ex.execute(.type(text: String(repeating: "a", count: 49)), mapping: nil)
        #expect(!result.ok && result.error == "text_input_unverified")
        #expect(poster.log.count == 1)
    }

    @Test func missingChunkStopsBeforeTheNextOne() {
        let poster = RecordingPoster()
        let ex = executor(poster)
        let target = process
        ex.textEditTarget = { _, _ in .document(target, current: { true }, matches: { _ in false }) }
        let result = ex.execute(.type(text: String(repeating: "z", count: 70)), mapping: nil)
        #expect(!result.ok && result.error == "text_input_unverified")
        #expect(poster.log.count == 1)
    }

    @Test func missingEditorAndSecureFocusBlockInput() {
        let poster = RecordingPoster()
        let ex = executor(poster)
        ex.typesIntoSecureField = { true }
        #expect(ex.execute(.type(text: "test"), mapping: nil).error == "secure_field")
        ex.typesIntoSecureField = { false }
        ex.textEditTarget = { _, _ in .unavailable }
        #expect(ex.execute(.type(text: "test"), mapping: nil).error == "stale_target")
        #expect(poster.log.isEmpty)
    }
}
