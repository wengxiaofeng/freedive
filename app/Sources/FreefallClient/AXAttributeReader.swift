import ApplicationServices
import Foundation

/// One bounded read of related attributes, including any retry. Confined to
/// the caller's queue. Never retries an input event or an AX mutation.
final class AXAttributeReader {
    let pid: pid_t
    let deadline: TimeInterval
    private var retried = false
    var inTime: Bool { ProcessInfo.processInfo.systemUptime < deadline }

    init(pid: pid_t, deadline: TimeInterval = ProcessInfo.processInfo.systemUptime + 0.25) {
        self.pid = pid
        self.deadline = deadline
    }

    // A busy app may temporarily fail to answer. Retry just that read on
    // the same AX object, at most once across the entire validation.
    func request(_ copy: (Float) -> AXError) -> Bool {
        func attempt() -> AXError {
            let remaining = deadline - ProcessInfo.processInfo.systemUptime
            guard remaining >= 0.001 else { return .failure }
            return copy(Float(min(remaining, 0.08)))
        }
        let result = attempt()
        if result != .cannotComplete || retried { return result == .success && inTime }
        retried = true
        return attempt() == .success && inTime
    }

    // AX can report an error for a single attribute even when the overall
    // request succeeded. Membership, ranges and other ordinary AXValues
    // must not be confused with wrapped AX errors.
    static func status(_ values: [AnyObject]) -> AXError {
        var status = AXError.success
        for value in values where CFGetTypeID(value) == AXValueGetTypeID() {
            let attribute = value as! AXValue
            guard AXValueGetType(attribute) == .axError else { continue }
            var error = AXError.success
            guard AXValueGetValue(attribute, .axError, &error) else { return .failure }
            switch error {
            case .noValue, .attributeUnsupported: continue
            case .cannotComplete: status = error
            default: return .failure
            }
        }
        return status
    }

    func read(_ node: AXUIElement, _ keys: [String]) -> [AnyObject]? {
        var result: [AnyObject]?
        guard request({ timeout in
            guard AXNode(node).pid == pid, AXUIElementSetMessagingTimeout(node, timeout) == .success else { return .failure }
            var raw: CFArray?
            let error = AXUIElementCopyMultipleAttributeValues(node, keys as CFArray, [], &raw)
            guard error == .success else { return error }
            guard let values = raw as? [AnyObject], values.count == keys.count else { return .failure }
            result = values
            return Self.status(values)
        }) else { return nil }
        return result
    }
}
