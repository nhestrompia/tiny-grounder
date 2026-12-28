import Foundation

/// A one-shot, interactive helper can exit with a useful alternative while Vision is still
/// loading its accurate recognizer. The parent process owns the hard timeout. Never use
/// this for redaction or verification, where missing a line would change the outcome.
public final class InteractiveOCR {
    private let lock = NSLock()
    private let ready = DispatchSemaphore(value: 0)
    private var result: Result<Data, Error>?

    private func finish(_ value: Result<Data, Error>) {
        lock.lock()
        defer { lock.unlock() }
        guard result == nil else { return }
        result = value
        ready.signal()
    }

    public static func recognize(
        imagePath: String,
        environment: [String: String] = ProcessInfo.processInfo.environment,
        after delay: DispatchTimeInterval = .seconds(2),
        accurate: @escaping () throws -> Data,
        fallback: @escaping () throws -> Data?
    ) throws -> Data {
        // Collectors, redaction and task checkers use the synchronous accurate
        // path, even if a flag intended for another image was inherited.
        guard environment["TINY_GROUNDER_INTERACTIVE_OCR"] == imagePath else {
            return try accurate()
        }
        return try race(after: delay, accurate: accurate, fallback: fallback)
    }

    static func race(
        after delay: DispatchTimeInterval = .seconds(2),
        accurate: @escaping () throws -> Data,
        fallback: @escaping () throws -> Data?
    ) throws -> Data {
        let job = InteractiveOCR()
        DispatchQueue.global(qos: .userInitiated).async {
            job.finish(Result { try accurate() })
        }
        if job.ready.wait(timeout: .now() + delay) == .timedOut {
            DispatchQueue.global(qos: .userInitiated).async {
                // A failed or empty fast read must never displace the accurate result.
                if let data = try? fallback() { job.finish(.success(data)) }
            }
            job.ready.wait()
        }
        job.lock.lock()
        defer { job.lock.unlock() }
        // Only finish signals ready, after installing the single final result.
        return try job.result!.get()
    }
}
