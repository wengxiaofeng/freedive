import ApplicationServices
import Testing
@testable import FreefallClient

@Suite struct InputFocusRecoveryTests {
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
