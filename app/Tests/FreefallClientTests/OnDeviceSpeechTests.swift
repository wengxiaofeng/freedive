import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Push to talk always has a path that works: when the brain's speech paths
/// fail, Apple's on-device speech transcribes the app's own copy. A fake
/// recognizer stands in for Apple's; no microphone, no window, no network.
final class FakeRecognizer: OnDeviceRecognizer {
    var onDevice: Bool
    var allowed: Bool
    var result: Result<String, Error>
    var heard: [Data] = []
    var beforeResult: (@MainActor () -> Void)?

    init(onDevice: Bool = true, allowed: Bool = true, result: Result<String, Error> = .success("open safari")) {
        self.onDevice = onDevice
        self.allowed = allowed
        self.result = result
    }

    func supportsOnDevice(_ locale: Locale) -> Bool { onDevice }
    func authorize() async -> Bool { allowed }
    func transcribe(_ pcm: Data, locale: Locale) async throws -> String {
        heard.append(pcm)
        await beforeResult?()
        return try result.get()
    }
}

@MainActor @Suite struct OnDeviceSpeechTests {
    @Test func theOrderIsConfiguredThenDownloadedThenAppleThenSetUp() {
        #expect(SpeechFallback.order == [.configured, .downloadedLocal, .appleOnDevice, .setUp])
    }

    @Test func appleIsChosenOnlyWhenTheBrainAskedAndItRunsOnDevice() async {
        let en = Locale(identifier: "en-US")
        #expect(await SpeechFallback.choose(brainAsked: true, recognizer: FakeRecognizer(), locale: en, hasAudio: true)
            == .appleOnDevice)
        #expect(await SpeechFallback.choose(brainAsked: false, recognizer: FakeRecognizer(), locale: en, hasAudio: true)
            == .setUp)
        #expect(await SpeechFallback.choose(brainAsked: true, recognizer: nil, locale: en, hasAudio: true) == .setUp)
        #expect(await SpeechFallback.choose(brainAsked: true, recognizer: FakeRecognizer(), locale: en, hasAudio: false)
            == .setUp)
        #expect(await SpeechFallback.choose(brainAsked: true, recognizer: FakeRecognizer(allowed: false), locale: en,
                                            hasAudio: true) == .setUp)
    }

    @Test func aLanguageWithoutOnDeviceRecognitionNeverGoesToAServer() async {
        let r = FakeRecognizer(onDevice: false)
        #expect(await SpeechFallback.choose(brainAsked: true, recognizer: r, locale: Locale(identifier: "xx"),
                                            hasAudio: true) == .setUp)
        #expect(r.heard.isEmpty)
    }

    @Test func theRealRequestIsAlwaysOnDevice() {
        let request = AppleOnDeviceSpeech.request()
        #expect(request.requiresOnDeviceRecognition)
        #expect(!request.shouldReportPartialResults)
    }

    @Test func pushToTalkPCMBecomesA24kMonoBuffer() throws {
        let pcm = PCMChunker.littleEndian([1, -2, 300])
        let b = try #require(AppleOnDeviceSpeech.buffer(pcm))
        #expect(b.format.sampleRate == 24_000 && b.format.channelCount == 1)
        #expect(b.frameLength == 3)
        let s = try #require(b.int16ChannelData?[0])
        #expect([s[0], s[1], s[2]] == [1, -2, 300])
        #expect(AppleOnDeviceSpeech.buffer(Data()) == nil)
    }

    @Test func theLocaleIsTheVoiceLanguageElseTheMacs() {
        #expect(SpeechFallback.locale(voiceLanguage: "fr").identifier == "fr")
        #expect(SpeechFallback.locale(voiceLanguage: "") == Locale.current)
    }

    // MARK: - Through the session

    func session(_ r: FakeRecognizer?) -> (ClientSession, () -> [Envelope], () -> [ErrorEvent]) {
        var cfg = SessionConfig()
        cfg.mode = .dryRun
        cfg.inputTap = false
        cfg.captureEnabled = false
        cfg.onDeviceSpeech = r
        let s = ClientSession(config: cfg, overlay: OverlayController())
        var sent: [Envelope] = []
        var errors: [ErrorEvent] = []
        s.connection.sentTap = { sent.append($0) }
        s.events.error = { errors.append($0) }
        return (s, { sent }, { errors })
    }

    func audioError(_ s: ClientSession, fallback: Bool?) {
        var data: JSONValue = ["code": .string("audio"), "message": .string("No key for OpenAI speech. See Settings.")]
        if let fallback { data = ["code": .string("audio"), "message": data["message"]!, "speech_fallback": .bool(fallback)] }
        s.handle(Envelope(type: EventType.error, ts: 0, data: data))
    }

    func talk(_ s: ClientSession) {
        s.beginTalk()
        s.sendAudio(PCMChunker.littleEndian([100, -100, 200]), seq: 1)
        s.sendAudio(PCMChunker.littleEndian([50]), seq: 2)
        s.endAudio()
    }

    func waitFor(_ done: () -> Bool) async throws {
        for _ in 0..<200 where !done() { try await Task.sleep(nanoseconds: 5_000_000) }
    }

    @Test func aRecordingTheBrainCouldNotTranscribeIsSentAsTextFromAppleOnDevice() async throws {
        let r = FakeRecognizer()
        let (s, sent, errors) = session(r)
        talk(s)
        audioError(s, fallback: true)
        try await waitFor { sent().contains { $0.type == EventType.inputTextAppend } }
        let text = try #require(sent().last { $0.type == EventType.inputTextAppend })
        #expect(text.data["text"]?.string == "open safari")
        #expect(text.data["spoken"]?.bool == true)  // handled as speech: a stop word stops
        #expect(r.heard == [PCMChunker.littleEndian([100, -100, 200, 50])])  // the whole recording, once
        #expect(errors().isEmpty)
        #expect(s.talkPCM.isEmpty)  // not kept after use
    }

    @Test func whenAppleCannotHearItTheBrainsMessageShows() async throws {
        let (s, sent, errors) = session(FakeRecognizer(result: .failure(OnDeviceSpeechError.nothingHeard)))
        talk(s)
        audioError(s, fallback: true)
        try await waitFor { !errors().isEmpty }
        #expect(errors().map(\.message) == ["No key for OpenAI speech. See Settings."])
        #expect(!sent().contains { $0.type == EventType.inputTextAppend })
    }

    @Test func withoutTheBrainsFlagNothingIsTranscribedHere() {
        let r = FakeRecognizer()
        let (s, sent, errors) = session(r)
        talk(s)
        audioError(s, fallback: nil)
        #expect(errors().count == 1 && r.heard.isEmpty)
        #expect(!sent().contains { $0.type == EventType.inputTextAppend })
    }

    @Test func aClientWithoutTheRecognizerKeepsNoAudio() {
        let (s, _, errors) = session(nil)
        talk(s)
        #expect(s.talkPCM.isEmpty)
        audioError(s, fallback: true)
        #expect(errors().count == 1)
    }

    @Test func eachPushToTalkStartsAFreshCopy() {
        let (s, _, _) = session(FakeRecognizer())
        talk(s)
        s.beginTalk()
        #expect(s.talkPCM.isEmpty)
        s.sendAudio(PCMChunker.littleEndian([7]), seq: 3)
        #expect(s.talkPCM == PCMChunker.littleEndian([7]))
        s.endAudio()
        s.sendAudio(PCMChunker.littleEndian([8]), seq: 4)  // after release (Live streams this way): not kept
        #expect(s.talkPCM == PCMChunker.littleEndian([7]))
    }

    private func codex(_ s: ClientSession) {
        s.handle(Envelope(type: EventType.sessionCreated, ts: 0, data: ["session": "s1", "provider": "codex:default"]))
    }

    private func active(_ s: ClientSession, _ id: String) {
        s.handle(Envelope(type: EventType.taskUpdated, ts: 0, data: ["state": "active", "task_id": .string(id)]))
    }

    @Test func typedAndSpokenCorrectionsTargetTheTaskTheUserSaw() async throws {
        let (s, sent, _) = session(FakeRecognizer())
        defer { s.close() }
        codex(s)
        s.sendText("start")
        #expect(sent().last?.data["expected_task_id"]?.string == "")
        active(s, "3")
        s.sendText("change")
        #expect(sent().last?.data["expected_task_id"]?.string == "3")
        s.sendText("old", replay: true)
        #expect(sent().last?.data["expected_task_id"] == nil)
        talk(s)
        #expect(sent().last?.data["expected_task_id"]?.string == "3")
        audioError(s, fallback: true)
        let recognition = try #require(s.onDeviceTranscription)
        await recognition.value
        let correction = try #require(sent().last { $0.type == EventType.inputTextAppend })
        #expect(correction.data["spoken"]?.bool == true)
        #expect(correction.data["expected_task_id"]?.string == "3")
        s.beginTalk()
        s.sendAudio(Data([1, 2]), seq: 4, pushToTalk: true)
        active(s, "4")
        #expect(!s.endAudio())
        #expect(sent().last?.type == EventType.inputAudioEnd)
        #expect(sent().last?.data["expected_task_id"]?.string == "3")
        #expect(s.talkPCM.isEmpty)
    }

    @Test func lateAppleResultsCannotResumeAStoppedOrReplacedTask() async throws {
        for event in ["stop", "replace", "record", "close"] {
            let r = FakeRecognizer()
            let (s, sent, errors) = session(r)
            defer { s.close() }
            codex(s)
            active(s, "1")
            talk(s)
            r.beforeResult = { [weak s] in
                guard let s else { return }
                switch event {
                case "stop": s.userStop()
                case "replace": active(s, "2")
                case "record": s.beginTalk()
                default: s.close()
                }
            }
            audioError(s, fallback: true)
            let recognition = try #require(s.onDeviceTranscription)
            await recognition.value
            #expect(r.heard.count == 1)
            #expect(recognition.isCancelled)
            #expect(!sent().contains { $0.type == EventType.inputTextAppend })
            #expect(errors().isEmpty)
            if event == "stop" { #expect(s.stopped) }
        }
    }

    @Test func typedCorrectionSupersedesAnAppleReplyOnTheSameTask() async throws {
        for alreadyRecognizing in [false, true] {
            let r = FakeRecognizer()
            let (s, sent, _) = session(r)
            defer { s.close() }
            codex(s)
            active(s, "1")
            talk(s)
            let id = try #require(sent().last?.data["recording_id"]?.string)
            if !alreadyRecognizing { s.sendText("wait") }
            r.beforeResult = { [weak s] in s?.sendText("wait") }
            s.handle(Envelope(type: EventType.error, ts: 0, data: [
                "code": "audio", "message": "Cannot transcribe", "speech_fallback": true,
                "recording_id": .string(id),
            ]))
            if alreadyRecognizing {
                let recognition = try #require(s.onDeviceTranscription)
                await recognition.value
                #expect(recognition.isCancelled)
            }
            #expect(s.onDeviceTranscription == nil && s.talkPCM.isEmpty)
            let texts = sent().filter { $0.type == EventType.inputTextAppend }
            #expect(texts.count == 1 && texts.first?.data["text"]?.string == "wait")
        }
    }

    @Test func changingTasksWhileHoldingTalkDropsTrailingPCMButEndsTheOriginalRecording() {
        let (s, sent, _) = session(FakeRecognizer())
        defer { s.close() }
        codex(s)
        active(s, "1")
        s.beginTalk()
        s.sendAudio(Data([1, 2]), seq: 1, pushToTalk: true)
        active(s, "1")  // an update to the same task is harmless
        s.sendAudio(Data([3, 4]), seq: 2, pushToTalk: true)
        active(s, "2")
        s.sendAudio(Data([5, 6]), seq: 3, pushToTalk: true)
        #expect(s.connection.sentFrames == 2 && s.talkPCM.isEmpty)
        #expect(!s.endAudio())
        #expect(!s.endAudio())
        let ends = sent().filter { $0.type == EventType.inputAudioEnd }
        #expect(ends.count == 1 && ends.first?.data["expected_task_id"]?.string == "1")
        #expect(ends.first?.data["recording_id"]?.string != nil)
        s.beginTalk()
        s.sendAudio(Data([7, 8]), seq: 4, pushToTalk: true)
        #expect(s.connection.sentFrames == 3 && s.talkPCM == Data([7, 8]))
        #expect(s.endAudio())
        #expect(sent().last?.data["expected_task_id"]?.string == "2")
    }

    @Test func onlyTheMatchingFallbackCanTakeTheLatestRecordingOnTheSameTask() async throws {
        let r = FakeRecognizer()
        let (s, sent, errors) = session(r)
        defer { s.close() }
        codex(s)
        active(s, "1")
        talk(s)
        let first = try #require(sent().last?.data["recording_id"]?.string)
        #expect(UUID(uuidString: first) != nil)
        s.beginTalk()
        let pcm = PCMChunker.littleEndian([7, 8, 9])
        s.sendAudio(pcm, seq: 3, pushToTalk: true)
        s.endAudio()
        let second = try #require(sent().last?.data["recording_id"]?.string)
        #expect(first != second)
        func failed(_ recording: String) {
            s.handle(Envelope(type: EventType.error, ts: 0, data: [
                "code": "audio", "message": "Cannot transcribe", "speech_fallback": true,
                "recording_id": .string(recording),
            ]))
        }
        failed(first)
        #expect(s.onDeviceTranscription == nil && s.talkPCM == pcm)
        failed(second)
        let recognition = try #require(s.onDeviceTranscription)
        await recognition.value
        failed(second)
        #expect(r.heard == [pcm] && errors().isEmpty)
        #expect(sent().last?.data["recording_id"]?.string == second)
        #expect(sent().filter { $0.type == EventType.inputTextAppend }.count == 1)
    }

    @Test func codexTalkFreezesAQueuedClickEvenBeforeTheFirstAudioChunk() async throws {
        let (s, sent, _) = session(FakeRecognizer())
        defer { s.close() }
        codex(s)
        active(s, "1")
        func click(_ id: String) {
            s.handle(Envelope(type: EventType.commands, ts: 0, data: [
                "cmds": [["cmd_id": .string(id), "line": "press a", "mode": "dry-run"]],
            ]))
        }
        s.work.suspend()
        click("before")
        click("queued")
        s.beginTalk()
        #expect(s.talk.inputEpoch == nil)
        click("late")
        // A queued command must stay stale even if the executor thread
        // starts only after the talk keys are back up.
        s.endAudio()
        s.work.resume()
        try await waitFor { !s.busy }
        s.beginTalk()
        click("during")
        let results = try sent().filter { $0.type == EventType.commandResults }
            .flatMap { try $0.payload(CommandResults.self).results }
        #expect(results.map(\.cmd_id) == ["before", "queued", "late", "during"])
        #expect(results.allSatisfy { !$0.ok && $0.error == "stale_target" })
        s.endAudio()
        click("new")
        try await waitFor { !s.busy }
        let event = try #require(sent().last)
        let ack = try event.payload(CommandResults.self)
        #expect(ack.results.first?.ok == true)
    }

    @Test func micStartFailureStopsTheInterruptedTaskAndClearsTheRecording() {
        let (s, sent, _) = session(FakeRecognizer())
        defer { s.close() }
        codex(s)
        active(s, "1")
        s.beginTalk()
        s.talkStartFailed()
        #expect(s.stopped && s.talk.inputEpoch != nil && !s.endAudio())
        #expect(sent().last?.type == EventType.inputNack)
    }

    @Test func escapeDuringPushToTalkCancelsTheRecordingAndDropsLateChunks() {
        let (s, sent, _) = session(FakeRecognizer())
        var cancels = 0
        s.events.cancelTalk = { cancels += 1 }
        s.beginTalk()
        s.sendAudio(Data([1, 2]), seq: 1, pushToTalk: true)
        s.userInput(.killAll)
        s.sendAudio(Data([3, 4]), seq: 2, pushToTalk: true)
        #expect(!s.endAudio())
        #expect(cancels == 1 && s.stopped && s.talkPCM.isEmpty)
        #expect(s.connection.sentFrames == 1)
        #expect(!sent().contains { $0.type == EventType.inputAudioEnd })
    }
}
