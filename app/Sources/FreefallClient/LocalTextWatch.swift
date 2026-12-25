import Foundation
import FreefallCore
import Vision

/// Only these states reach the UI. Neither recognized text nor the search
/// term belongs in an event, log, task record, announcement or history.
public enum LocalTextWatchStatus: Equatable, Sendable {
    case watching, found, cancelled, timedOut, failed, unavailable, missingTerm

    /// nil means an ordinary request. An empty string is still a local
    /// request, so a malformed command cannot fall through to the model.
    public static func term(in request: String) -> String? {
        let parts = request.split(maxSplits: 1, whereSeparator: \.isWhitespace)
        guard let command = parts.first, ["/ocr", "/找字"].contains(command.lowercased()) else { return nil }
        return parts.count == 1 ? "" : parts[1].trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

/// Main-queue state, one already-masked frame on the Vision queue at a
/// time. Drop intervening frames instead of building a queue of screenshots.
final class LocalTextWatch {
    typealias Recognizer = (Data, String) throws -> CGRect?
    private let queue = DispatchQueue(label: "freefall.vision", qos: .utility)
    private let recognize: Recognizer
    private var deadline: DispatchWorkItem?
    private var ticket = UUID()
    private var term: String?
    private(set) var working = false
    private var lastSample = -Double.infinity
    var onStatus: (LocalTextWatchStatus) -> Void = { _ in }
    var running: Bool { term != nil }

    init(recognize: @escaping Recognizer = LocalTextWatch.find) {
        self.recognize = recognize
    }

    func start(_ text: String, timeout: TimeInterval = 120) {
        cancel()
        guard !text.isEmpty else { onStatus(.missingTerm); return }
        term = text
        lastSample = -.infinity
        let end = DispatchWorkItem { [weak self, ticket] in
            guard let self, self.ticket == ticket else { return }
            self.finish(.timedOut)
        }
        deadline = end
        DispatchQueue.main.asyncAfter(deadline: .now() + timeout, execute: end)
        onStatus(.watching)
    }

    func cancel() { finish(.cancelled) }

    private func finish(_ status: LocalTextWatchStatus) {
        guard running else { return }
        ticket = UUID()
        term = nil
        deadline?.cancel()
        deadline = nil
        onStatus(status)
    }

    /// Vision's normalized coordinates start at the lower left. Input to
    /// Mapping uses the upper left pixel of the cropped or full screenshot.
    static func pixel(_ rect: CGRect, width: Int, height: Int) -> (x: Int, y: Int)? {
        guard width > 0, height > 0, !rect.isEmpty,
              (0...1).contains(rect.midX), (0...1).contains(rect.midY) else { return nil }
        return (min(width - 1, Int(rect.midX * Double(width))),
                min(height - 1, Int((1 - rect.midY) * Double(height))))
    }

    func sample(_ frame: CapturedFrame, accept: @escaping (Int, Int) -> Bool) {
        guard let term, !working, frame.ts - lastSample >= 0.6 else { return }
        working = true
        lastSample = frame.ts
        queue.async { [weak self, ticket, recognize, jpeg = frame.jpeg, width = frame.width, height = frame.height] in
            let result = autoreleasepool { Result { try recognize(jpeg, term) } }
            DispatchQueue.main.async { [weak self] in
                guard let self else { return }
                self.working = false
                guard ticket == self.ticket, self.running else { return }
                switch result {
                case .failure: self.finish(.failed)
                case .success(let rect):
                    if let rect, let p = Self.pixel(rect, width: width, height: height),
                       accept(p.x, p.y), ticket == self.ticket { self.finish(.found) }
                }
            }
        }
    }

    static func match(_ text: String, term: String) -> Range<String.Index>? {
        text.range(of: term, options: [.caseInsensitive, .widthInsensitive])
    }

    /// Vision runs on-device. Extract just the first matching location from
    /// this image and let all candidate strings go before returning to UI.
    static func find(_ jpeg: Data, _ term: String) throws -> CGRect? {
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.recognitionLanguages = ["zh-Hans", "zh-Hant", "en-US"]
        request.usesLanguageCorrection = false
        try VNImageRequestHandler(data: jpeg, options: [:]).perform([request])
        for item in request.results ?? [] {
            guard let line = item.topCandidates(1).first, line.confidence >= 0.5,
                  let range = match(line.string, term: term) else { continue }
            return (try? line.boundingBox(for: range))?.boundingBox ?? item.boundingBox
        }
        return nil
    }
}
