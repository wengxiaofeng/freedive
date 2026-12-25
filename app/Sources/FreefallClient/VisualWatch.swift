import Foundation
import FreefallCore

/// The controller owns a single in-flight command. Sample only the masked JPEG
/// being sent to the brain. Retain no image backlog on a slow accessibility call.
final class VisualWatch {
    struct Target {
        let process: ProcessIdentity
        let window: UInt32
        let mapping: Mapping

        enum Decision { case sample, skip, cancel }

        func check(_ frame: CapturedFrame, bound: ProcessIdentity?) -> Decision {
            guard bound == process, frame.windowIDs.contains(window) else { return .cancel }
            // Floating controls can temporarily add a surface to the mask.
            // Never test a composite frame or extend the original deadline.
            guard frame.soleWindow == window else { return .skip }
            return frame.mapping == mapping ? .sample : .cancel
        }
    }

    private let spec: VisualTrigger
    private let worker: DispatchQueue
    private let deadline: DispatchTime
    private let guardInput: () -> Bool
    private let lock = NSLock()
    private var cancelled = false
    private var busy = false // main queue
    private var armed = false // worker queue
    private var timer: DispatchWorkItem?
    private let prepare: () -> Bool
    private let control: (Bool, @escaping () -> Bool) -> Bool
    private var completion: ((ExecOutcome) -> Void)?

    init(_ spec: VisualTrigger, queue: DispatchQueue, allowed: @escaping () -> Bool, prepare: @escaping () -> Bool,
         control: @escaping (Bool, @escaping () -> Bool) -> Bool,
         completion: @escaping (ExecOutcome) -> Void) {
        self.spec = spec
        self.worker = queue
        self.guardInput = allowed
        self.prepare = prepare
        self.control = control
        self.completion = completion
        deadline = .now() + .milliseconds(spec.timeoutMS)
        let expiry = DispatchWorkItem { [weak self] in self?.fail("watch_timeout") }
        timer = expiry
        DispatchQueue.main.asyncAfter(deadline: deadline, execute: expiry)
    }

    private func valid() -> Bool {
        guardInput() && DispatchTime.now() < deadline && lock.withLock { !cancelled }
    }

    func cancel() {
        lock.withLock { cancelled = true }
        timer?.cancel()
        timer = nil
        completion = nil
    }

    func fail(_ reason: String) {
        finish(ExecOutcome(ok: false, error: reason, via: "visual-watch"))
    }

    private func finish(_ result: ExecOutcome) {
        let deliver = completion
        cancel()
        deliver?(result)
    }

    func sample(_ jpeg: Data) {
        guard !busy, completion != nil else { return }
        busy = true
        worker.async { [weak self] in
            guard let self else { return }
            let outcome = autoreleasepool { self.evaluate(jpeg) }
            DispatchQueue.main.async {
                self.busy = false
                guard self.completion != nil else { return }
                guard self.valid() else {
                    self.fail(DispatchTime.now() >= self.deadline ? "watch_timeout" : "watch_cancelled")
                    return
                }
                if let outcome { self.finish(outcome) }
            }
        }
    }

    private func evaluate(_ jpeg: Data) -> ExecOutcome? {
        guard valid() else { return nil }
        if !armed && spec.pauseOnMatch && !prepare() {
            return ExecOutcome(ok: false, error: "watch_unavailable", via: "none")
        }
        guard let match = spec.matches(jpeg) else {
            return ExecOutcome(ok: false, error: "watch_invalid_frame", via: "visual-watch")
        }
        // Check the initial state before starting. A match on an already
        // paused image must never toggle playback back on.
        if match {
            if spec.pauseOnMatch && !control(false, valid) {
                return ExecOutcome(ok: false, error: "watch_unverified", via: "visual-watch")
            }
            let receipt = spec.pauseOnMatch ? "paused" : "matched"
            return ExecOutcome(ok: true, via: "visual-watch", observed: ["watch": receipt])
        }
        if !armed {
            armed = true
            if spec.startPlayback && !control(true, valid) {
                return ExecOutcome(ok: false, error: "watch_unverified", via: "visual-watch")
            }
        }
        return nil
    }
}
