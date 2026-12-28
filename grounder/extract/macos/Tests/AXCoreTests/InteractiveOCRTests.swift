import XCTest
@testable import AXCore

final class InteractiveOCRTests: XCTestCase {
    enum Failure: Error { case unavailable }

    func testHealthyAccurateReadNeverStartsFallback() throws {
        let result = try InteractiveOCR.recognize(accurate: { Data() }, fallback: {
            XCTFail("Should not schedule fast recognition")
            return nil
        })
        XCTAssertEqual(result, Data())
    }

    func testStalledRecognizerCanReturnFastRead() throws {
        let release = DispatchSemaphore(value: 0)
        defer { release.signal() }
        let result = try InteractiveOCR.recognize(after: .milliseconds(0), accurate: {
            _ = release.wait(timeout: .now() + 2)
            return Data([1])
        }, fallback: { Data([2]) })
        XCTAssertEqual(result, Data([2]))
    }

    func testEmptyOrFailedFastReadKeepsAccurateResult() throws {
        for throwsError in [false, true] {
            let release = DispatchSemaphore(value: 0)
            let result = try InteractiveOCR.recognize(after: .milliseconds(0), accurate: {
                XCTAssertEqual(release.wait(timeout: .now() + 2), .success)
                return Data([1])
            }, fallback: {
                defer { release.signal() }
                if throwsError { throw Failure.unavailable }
                return nil
            })
            XCTAssertEqual(result, Data([1]))
        }
    }

    func testPrimaryErrorIsPreserved() {
        XCTAssertThrowsError(try InteractiveOCR.recognize(accurate: { throw Failure.unavailable },
                                                           fallback: { Data([2]) })) { error in
            XCTAssertTrue(error is Failure)
        }
    }
}
