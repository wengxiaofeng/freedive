import ApplicationServices
import Foundation
import Testing
@testable import FreefallClient

@Suite struct InputFocusRecoveryTests {
    @Test func batchedFocusReadDistinguishesAConfirmedVacancyFromAnError() {
        let window = AXUIElementCreateApplication(200100)
        let field = AXUIElementCreateApplication(200101)
        let other = AXUIElementCreateApplication(200102)
        func classify(_ raw: AnyObject) -> InputFocusRecovery.Focus {
            InputFocusRecovery.classify(raw, window: window, control: field)
        }
        #expect(classify(field) == .target)
        #expect(classify(window) == .vacant)
        #expect(classify(other) == .blocked)
        #expect(classify(NSNull()) == .blocked)
        for var error in [AXError.noValue, .cannotComplete, .apiDisabled, .invalidUIElement, .attributeUnsupported] {
            let value = AXValueCreate(.axError, &error)!
            #expect(classify(value) == (error == .noValue ? .vacant : .blocked))
        }
    }

    @Test func naturalRecoveryAndDelayedFocusAcknowledgement() {
        typealias Focus = InputFocusRecovery.Focus
        let cases: [([Focus], Int, Bool)] = [
            ([.target], 0, true),
            ([.vacant, .target], 0, true),
            ([.vacant, .blocked, .target], 0, false),
            ([.vacant, .vacant, .vacant, .target], 1, true),
            ([.vacant, .vacant, .blocked, .target], 1, false),
            (Array(repeating: .vacant, count: 6), 1, false),
        ]
        for (samples, expectedWrites, expectedResult) in cases {
            var input = samples.makeIterator(), writes = 0
            let result = InputFocusRecovery.settle(allowed: { true }, sample: { input.next() ?? .blocked },
                                                   request: { writes += 1; return true }, pause: {})
            #expect(writes == expectedWrites)
            #expect(result == expectedResult)
        }
    }

    @Test func revocationDuringReadOrWriteImmediatelyStopsRecovery() {
        for stoppedAt in 1...3 {
            var reads = 0, writes = 0
            let result = InputFocusRecovery.settle(allowed: { reads < stoppedAt }, sample: {
                reads += 1
                return reads == 3 ? .target : .vacant
            }, request: { writes += 1; return true }, pause: {})
            #expect(!result)
            #expect(reads == stoppedAt)
            #expect(writes == (stoppedAt == 3 ? 1 : 0))
        }
    }

    @Test func onlyTheRetryCanUseTheLongerTimeout() {
        var limits = [Float]()
        let reader = AXAttributeReader(pid: 101, purpose: .inputValidation, deadline: ProcessInfo.processInfo.systemUptime + 2)
        #expect(reader.request { limit in
            limits.append(limit)
            return limits.count == 1 ? .cannotComplete : .success
        })
        #expect(reader.request { limit in limits.append(limit); return .success })
        #expect(limits == [0.08, 0.20, 0.08])
        let expired = AXAttributeReader(pid: 101, purpose: .inputValidation, deadline: ProcessInfo.processInfo.systemUptime - 1)
        #expect(!expired.request { _ in Issue.record("An expired read must not start"); return .success })
    }

    @Test func aMissingFocusIsDistinctFromAnErrorOrAnotherControl() {
        let window = AXUIElementCreateApplication(200100)
        let field = AXUIElementCreateApplication(200101)
        #expect(InputFocusRecovery.vacant(.noValue, element: nil, window: window))
        #expect(InputFocusRecovery.vacant(.success, element: window, window: window))
        #expect(!InputFocusRecovery.vacant(.success, element: field, window: window))
        #expect(!InputFocusRecovery.vacant(.success, element: nil, window: window))
        for failure in [AXError.invalidUIElement, .cannotComplete, .apiDisabled, .attributeUnsupported] {
            #expect(!InputFocusRecovery.vacant(failure, element: nil, window: window))
        }
    }

    @Test func failedAttributesOnlyRetryTransientErrorsAndKeepTheOriginalBudget() {
        func wrapped(_ code: AXError) -> AXValue {
            var value = code
            return AXValueCreate(.axError, &value)!
        }
        var range = CFRange(location: 0, length: 5)
        let good = [wrapped(.noValue), wrapped(.attributeUnsupported), AXValueCreate(.cfRange, &range)!]
        #expect(AXAttributeReader.status(good) == .success)
        #expect(AXAttributeReader.status([wrapped(.cannotComplete), wrapped(.invalidUIElement)]) == .failure)
        var attempts = 0
        let reader = AXAttributeReader(pid: 101)
        #expect(reader.request { _ in
            attempts += 1
            return AXAttributeReader.status(attempts == 1 ? [wrapped(.cannotComplete)] : good)
        })
        #expect(attempts == 2)
        #expect(!reader.request { _ in attempts += 1; return .cannotComplete })
        #expect(attempts == 3)
    }
}
