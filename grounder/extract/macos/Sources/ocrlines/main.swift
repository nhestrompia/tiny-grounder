// ocrlines: recognise text lines in a PNG with Apple's on-device Vision framework.
//
//   ocrlines <image.png>
//
// Prints JSON {"width": W, "height": H, "lines": [{"text": "...", "box": [x, y, w, h]}]} with boxes in image
// pixels, origin top-left. Used to redact personal text from collector screenshots; nothing leaves the machine.
import AXCore
import Foundation
import Vision
import ImageIO

func fail(_ message: String, code: Int32) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(code)
}

let args = CommandLine.arguments
guard args.count == 2 else { fail("usage: ocrlines <image.png>", code: 1) }
let url = URL(fileURLWithPath: args[1])
guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
      let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else { fail("cannot read \(args[1])", code: 2) }
let width = Double(image.width), height = Double(image.height)

func recognize(_ level: VNRequestTextRecognitionLevel) throws -> Data? {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = level
    request.usesLanguageCorrection = false
    try VNImageRequestHandler(cgImage: image, options: [:]).perform([request])
    var lines: [[String: Any]] = []
    for observation in request.results ?? [] {
        guard let candidate = observation.topCandidates(1).first else { continue }
        let b = observation.boundingBox  // normalised, origin bottom-left
        lines.append(["text": candidate.string,
                      "box": [b.minX * width, (1 - b.maxY) * height, b.width * width, b.height * height]])
    }
    var out: [String: Any] = ["width": Int(width), "height": Int(height), "lines": lines]
    if level == .fast {
        guard !lines.isEmpty else { return nil }
        out["recognition"] = "fast"
    }
    return try JSONSerialization.data(withJSONObject: out)
}

do {
    // Opt in only for interactive reads. Collectors, redaction and task checkers retain
    // the original accurate-only invocation, including valid empty images.
    let data: Data
    // Bind opt-in to this one private input, so an inherited flag cannot
    // change how a later caller recognises a different image.
    if ProcessInfo.processInfo.environment["TINY_GROUNDER_INTERACTIVE_OCR"] == args[1] {
        data = try InteractiveOCR.recognize(accurate: { try recognize(.accurate)! },
                                            fallback: { try recognize(.fast) })
    } else {
        data = try recognize(.accurate)!
    }
    FileHandle.standardOutput.write(data)
} catch {
    fail("recognition failed: \(error)", code: 3)
}
