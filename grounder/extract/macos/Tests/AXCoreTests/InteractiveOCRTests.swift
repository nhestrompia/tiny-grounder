import XCTest
@testable import AXCore

final class InteractiveOCRTests: XCTestCase {
    enum Failure: Error { case unavailable }

    func testHealthyAccurateReadNeverStartsFallback() throws {
        let result = try InteractiveOCR.race(accurate: { Data() }, fallback: {
            XCTFail("Should not schedule fast recognition")
            return nil
        })
        XCTAssertEqual(result, Data())
    }

    func testAbsentOrUnrelatedOptInKeepsSynchronousAccurateRecognition() throws {
        let flag = "TINY_GROUNDER_INTERACTIVE_OCR"
        for environment in [[:], [flag: "1"], [flag: "/other.png"]] {
            let caller = Thread.current
            let result = try InteractiveOCR.recognize(
                imagePath: "/input.png", environment: environment, after: .milliseconds(0),
                accurate: {
                    XCTAssertTrue(Thread.current === caller)
                    return Data([1])
                }, fallback: {
                    XCTFail("Unrelated caller must never run fast OCR")
                    return Data([2])
                })
            XCTAssertEqual(result, Data([1]))
        }
    }

    func testMatchingPathLetsStalledRecognizerReturnFastRead() throws {
        let release = DispatchSemaphore(value: 0)
        defer { release.signal() }
        let result = try InteractiveOCR.recognize(
            imagePath: "/input.png", environment: ["TINY_GROUNDER_INTERACTIVE_OCR": "/input.png"],
            after: .milliseconds(0), accurate: {
                _ = release.wait(timeout: .now() + 2)
                return Data([1])
            }, fallback: { Data([2]) })
        XCTAssertEqual(result, Data([2]))
    }

    func testAccurateCanWinAfterFallbackStarts() throws {
        let started = DispatchSemaphore(value: 0)
        let release = DispatchSemaphore(value: 0)
        defer { release.signal() }
        let result = try InteractiveOCR.race(after: .milliseconds(0), accurate: {
            XCTAssertEqual(started.wait(timeout: .now() + 2), .success)
            return Data([1])
        }, fallback: {
            started.signal()
            _ = release.wait(timeout: .now() + 2)
            return Data([2])
        })
        XCTAssertEqual(result, Data([1]))
    }

    func testEmptyOrFailedFastReadKeepsAccurateResult() throws {
        for throwsError in [false, true] {
            let release = DispatchSemaphore(value: 0)
            let result = try InteractiveOCR.race(after: .milliseconds(0), accurate: {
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
        XCTAssertThrowsError(try InteractiveOCR.race(accurate: { throw Failure.unavailable },
                                                     fallback: { Data([2]) })) { error in
            XCTAssertTrue(error is Failure)
        }
    }
}
