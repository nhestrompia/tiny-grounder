// speechcli: on-device Apple speech recognition from audio files, streamed as JSON lines.
//
//   speechcli status [--locale en-US]
//   speechcli transcribe [--module auto|speech|dictation|sf] [--realtime] [--chunk-ms 100] [--locale en-US]
//                        [--context STRING]... [--context-map FILE.json] [--retention MODE] FILE...
//   speechcli stream [--module auto|speech|dictation] [--locale en-US] [--raw [--id NAME]] [--context STRING]...
//                    [--prepare after-final|at-begin] [--retention MODE]
//
// Contextual strings (file names, app names) bias recognition toward those words. `--context` applies
// to every file; `--context-map` is a JSON object {"FILE": ["string", ...]} for per-file strings. In
// `stream`, a "C" frame sets the strings for the next utterance (see Stream.swift). MODE is
// default|whileInUse|lingering|processLifetime (SpeechAnalyzer.Options.modelRetention).
//
// `stream` reads live audio from stdin (see Stream.swift for the framing) and emits the same events
// as they happen, so a caller sees partials while the user is still speaking.
//
// Each transcribe event is one JSON object per line on stdout:
//   {"event":"start","file":...,"module":...,"audio_s":...}
//   {"event":"partial","file":...,"t":seconds since the first audio chunk was fed,"text":...}
//   {"event":"end_audio","file":...,"t":...}
//   {"event":"final","file":...,"t":...,"text":...}
//   {"event":"summary","peak_rss_bytes":...,"module":...}
// With --realtime the file is fed at wall-clock speed, so "final.t - end_audio.t" is a realistic
// end-of-speech latency. Audio never leaves the machine; no network recognizer is used.
import AVFoundation
import Foundation
import Speech

let clock0 = DispatchTime.now().uptimeNanoseconds
func now() -> Double {
    let base = clock0  // globals initialise lazily: read the base before sampling the clock
    return Double(Int64(DispatchTime.now().uptimeNanoseconds) - Int64(base)) / 1e9
}

let emitLock = NSLock()

func emit(_ obj: [String: Any]) {
    emitLock.lock()
    defer { emitLock.unlock() }
    if let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]),
       let line = String(data: data, encoding: .utf8) {
        print(line)
        fflush(stdout)
    }
}

func peakRSS() -> Int {
    var usage = rusage()
    getrusage(RUSAGE_SELF, &usage)
    return Int(usage.ru_maxrss)  // bytes on macOS
}

struct Options {
    var command = "transcribe"
    var module = "auto"
    var realtime = false
    var chunkMs = 100
    var locale = "en-US"
    var files: [String] = []
    var raw = false
    var id = "utt"
    var context: [String] = []
    var contextMap: [String: [String]] = [:]
    var prepare = "after-final"
    var retention = "default"
}

func parseArgs() -> Options {
    var opts = Options()
    var args = Array(CommandLine.arguments.dropFirst())
    if let first = args.first, !first.hasPrefix("-") {
        opts.command = first
        args.removeFirst()
    }
    var i = 0
    while i < args.count {
        let a = args[i]
        switch a {
        case "--module": i += 1; opts.module = args[i]
        case "--realtime": opts.realtime = true
        case "--chunk-ms": i += 1; opts.chunkMs = Int(args[i]) ?? 100
        case "--locale": i += 1; opts.locale = args[i]
        case "--raw": opts.raw = true
        case "--id": i += 1; opts.id = args[i]
        case "--context": i += 1; opts.context.append(args[i])
        case "--context-map":
            i += 1
            if let d = FileManager.default.contents(atPath: args[i]),
               let m = try? JSONSerialization.jsonObject(with: d) as? [String: [String]] { opts.contextMap = m }
            else { FileHandle.standardError.write("cannot read --context-map \(args[i])\n".data(using: .utf8)!); exit(2) }
        case "--prepare": i += 1; opts.prepare = args[i]
        case "--retention": i += 1; opts.retention = args[i]
        default: opts.files.append(a)
        }
        i += 1
    }
    return opts
}

/// Reads a file and converts it to `format` (the analyzer's preferred format).
func loadAudio(_ path: String, to format: AVAudioFormat) throws -> AVAudioPCMBuffer {
    let file = try AVAudioFile(forReading: URL(fileURLWithPath: path))
    let src = file.processingFormat
    guard let inBuf = AVAudioPCMBuffer(pcmFormat: src, frameCapacity: AVAudioFrameCount(file.length)) else {
        throw NSError(domain: "speechcli", code: 1, userInfo: [NSLocalizedDescriptionKey: "buffer alloc failed"])
    }
    try file.read(into: inBuf)
    if src == format { return inBuf }
    guard let conv = AVAudioConverter(from: src, to: format) else {
        throw NSError(domain: "speechcli", code: 2, userInfo: [NSLocalizedDescriptionKey: "no converter \(src) -> \(format)"])
    }
    let ratio = format.sampleRate / src.sampleRate
    let cap = AVAudioFrameCount(Double(inBuf.frameLength) * ratio) + 1024
    guard let out = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: cap) else {
        throw NSError(domain: "speechcli", code: 3, userInfo: [NSLocalizedDescriptionKey: "out alloc failed"])
    }
    var fed = false
    var err: NSError?
    conv.convert(to: out, error: &err) { _, status in
        if fed { status.pointee = .endOfStream; return nil }
        fed = true
        status.pointee = .haveData
        return inBuf
    }
    if let err { throw err }
    return out
}

func slice(_ buf: AVAudioPCMBuffer, from: AVAudioFrameCount, count: AVAudioFrameCount) -> AVAudioPCMBuffer {
    let out = AVAudioPCMBuffer(pcmFormat: buf.format, frameCapacity: count)!
    out.frameLength = count
    let channels = Int(buf.format.channelCount)
    let bytesPerFrame = Int(buf.format.streamDescription.pointee.mBytesPerFrame)
    let srcList = UnsafeMutableAudioBufferListPointer(buf.mutableAudioBufferList)
    let dstList = UnsafeMutableAudioBufferListPointer(out.mutableAudioBufferList)
    for c in 0..<min(channels, srcList.count) {
        let src = srcList[c].mData!.advanced(by: Int(from) * bytesPerFrame)
        memcpy(dstList[c].mData!, src, Int(count) * bytesPerFrame)
    }
    return out
}

/// Feeds `buf` in chunks; paced to wall clock when realtime. Returns the time the last chunk went in.
func feed(_ buf: AVAudioPCMBuffer, chunkMs: Int, realtime: Bool, start: Double,
          _ push: (AVAudioPCMBuffer) -> Void) async -> Double {
    let rate = buf.format.sampleRate
    let step = AVAudioFrameCount(rate * Double(chunkMs) / 1000.0)
    var pos: AVAudioFrameCount = 0
    while pos < buf.frameLength {
        let n = min(step, buf.frameLength - pos)
        if realtime {
            let due = start + Double(pos + n) / rate  // a chunk is available once it has been "spoken"
            let wait = due - now()
            if wait > 0 { try? await Task.sleep(nanoseconds: UInt64(wait * 1e9)) }
        }
        push(slice(buf, from: pos, count: n))
        pos += n
    }
    return now()
}

func plain(_ s: AttributedString) -> String { String(s.characters) }

/// Current resident memory of this process (not the peak).
func currentRSS() -> Int {
    var info = mach_task_basic_info()
    var count = mach_msg_type_number_t(MemoryLayout<mach_task_basic_info>.size / MemoryLayout<natural_t>.size)
    let kr = withUnsafeMutablePointer(to: &info) {
        $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) { task_info(mach_task_self_, task_flavor_t(MACH_TASK_BASIC_INFO), $0, &count) }
    }
    return kr == KERN_SUCCESS ? Int(info.resident_size) : -1
}

func analyzerOptions(_ retention: String) -> SpeechAnalyzer.Options? {
    switch retention {
    case "whileInUse": return SpeechAnalyzer.Options(priority: .userInitiated, modelRetention: .whileInUse)
    case "lingering": return SpeechAnalyzer.Options(priority: .userInitiated, modelRetention: .lingering)
    case "processLifetime": return SpeechAnalyzer.Options(priority: .userInitiated, modelRetention: .processLifetime)
    default: return nil
    }
}

/// Contextual strings for one utterance: names the user is likely to say (files in view, running apps).
func applyContext(_ strings: [String], to analyzer: SpeechAnalyzer) async throws {
    let clean = strings.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
    if clean.isEmpty { return }
    let ctx = AnalysisContext()
    ctx.contextualStrings[.general] = clean
    try await analyzer.setContext(ctx)
}

func runAnalyzer(file: String, module: String, opts: Options) async throws {
    let requested = Locale(identifier: opts.locale)
    let transcriberModule: any SpeechModule
    var resultsTask: Task<Void, Error>
    var finalized = ""
    var volatile = ""
    var t0 = 0.0
    let lock = NSLock()

    func onResult(text: String, isFinal: Bool) {
        let combined: String = lock.withLock {
            if isFinal { finalized += text; volatile = "" } else { volatile = text }
            return (finalized + volatile).trimmingCharacters(in: .whitespaces)
        }
        emit(["event": "partial", "file": file, "t": now() - t0, "text": combined, "stable": isFinal])
    }

    if module == "speech" {
        guard let loc = await SpeechTranscriber.supportedLocale(equivalentTo: requested) else {
            throw NSError(domain: "speechcli", code: 10, userInfo: [NSLocalizedDescriptionKey: "locale unsupported by SpeechTranscriber"])
        }
        let t = SpeechTranscriber(locale: loc, transcriptionOptions: [], reportingOptions: [.volatileResults], attributeOptions: [])
        transcriberModule = t
        resultsTask = Task { for try await r in t.results { onResult(text: plain(r.text), isFinal: r.isFinal) } }
    } else {
        guard let loc = await DictationTranscriber.supportedLocale(equivalentTo: requested) else {
            throw NSError(domain: "speechcli", code: 11, userInfo: [NSLocalizedDescriptionKey: "locale unsupported by DictationTranscriber"])
        }
        let t = DictationTranscriber(locale: loc, contentHints: [.shortForm], transcriptionOptions: [.punctuation],
                                     reportingOptions: [.volatileResults], attributeOptions: [])
        transcriberModule = t
        resultsTask = Task { for try await r in t.results { onResult(text: plain(r.text), isFinal: r.isFinal) } }
    }

    if let req = try await AssetInventory.assetInstallationRequest(supporting: [transcriberModule]) {
        let ts = now()
        try await req.downloadAndInstall()
        emit(["event": "asset_install", "file": file, "seconds": now() - ts])
    }
    guard let format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [transcriberModule]) else {
        throw NSError(domain: "speechcli", code: 12, userInfo: [NSLocalizedDescriptionKey: "no audio format"])
    }
    let audio = try loadAudio(file, to: format)
    let audioS = Double(audio.frameLength) / format.sampleRate
    let analyzer = SpeechAnalyzer(modules: [transcriberModule], options: analyzerOptions(opts.retention))
    let context = opts.context + (opts.contextMap[file] ?? [])
    try await applyContext(context, to: analyzer)
    try await analyzer.prepareToAnalyze(in: format)
    let (stream, cont) = AsyncStream<AnalyzerInput>.makeStream()
    try await analyzer.start(inputSequence: stream)
    emit(["event": "start", "file": file, "module": module, "audio_s": audioS, "context_n": context.count])
    t0 = now()
    let endAudio = await feed(audio, chunkMs: opts.chunkMs, realtime: opts.realtime, start: t0) { cont.yield(AnalyzerInput(buffer: $0)) }
    emit(["event": "end_audio", "file": file, "t": endAudio - t0])
    cont.finish()
    try await analyzer.finalizeAndFinishThroughEndOfInput()
    try await resultsTask.value
    let text: String = lock.withLock { (finalized + volatile).trimmingCharacters(in: .whitespaces) }
    emit(["event": "final", "file": file, "t": now() - t0, "text": text])
}

func runSF(file: String, opts: Options) async throws {
    let status = await withCheckedContinuation { c in SFSpeechRecognizer.requestAuthorization { c.resume(returning: $0) } }
    guard status == .authorized else {
        throw NSError(domain: "speechcli", code: 20, userInfo: [NSLocalizedDescriptionKey: "speech recognition not authorized (\(status.rawValue))"])
    }
    guard let rec = SFSpeechRecognizer(locale: Locale(identifier: opts.locale)), rec.supportsOnDeviceRecognition else {
        throw NSError(domain: "speechcli", code: 21, userInfo: [NSLocalizedDescriptionKey: "on-device SFSpeechRecognizer unavailable"])
    }
    let request = SFSpeechAudioBufferRecognitionRequest()
    request.requiresOnDeviceRecognition = true
    request.shouldReportPartialResults = true
    request.contextualStrings = opts.context + (opts.contextMap[file] ?? [])
    let file0 = try AVAudioFile(forReading: URL(fileURLWithPath: file))
    let audio = try loadAudio(file, to: file0.processingFormat)
    let audioS = Double(audio.frameLength) / audio.format.sampleRate
    emit(["event": "start", "file": file, "module": "sf", "audio_s": audioS])
    let t0 = now()
    let text: String = try await withCheckedThrowingContinuation { c in
        var done = false
        _ = rec.recognitionTask(with: request) { result, error in
            if done { return }
            if let result {
                let s = result.bestTranscription.formattedString
                if result.isFinal { done = true; c.resume(returning: s) } else {
                    emit(["event": "partial", "file": file, "t": now() - t0, "text": s, "stable": false])
                }
            } else if let error { done = true; c.resume(throwing: error) }
        }
        Task {
            let end = await feed(audio, chunkMs: opts.chunkMs, realtime: opts.realtime, start: t0) { request.append($0) }
            emit(["event": "end_audio", "file": file, "t": end - t0])
            request.endAudio()
        }
    }
    emit(["event": "final", "file": file, "t": now() - t0, "text": text])
}

func resolveModule(_ m: String) -> String {
    if m != "auto" { return m }
    if SpeechTranscriber.isAvailable { return "speech" }
    return "dictation"
}

@main
struct Main {
    static func main() async {
        let opts = parseArgs()
        if opts.command == "status" {
            let loc = Locale(identifier: opts.locale)
            let st = await SpeechTranscriber.supportedLocale(equivalentTo: loc)
            let dt = await DictationTranscriber.supportedLocale(equivalentTo: loc)
            let installed = await SpeechTranscriber.installedLocales.map { $0.identifier }
            emit(["event": "status", "speech_transcriber_available": SpeechTranscriber.isAvailable,
                  "speech_locale": st?.identifier ?? NSNull(), "dictation_locale": dt?.identifier ?? NSNull(),
                  "installed_locales": installed,
                  "os": ProcessInfo.processInfo.operatingSystemVersionString])
            return
        }
        let module = resolveModule(opts.module)
        if opts.command == "stream" {
            await runStream(module: module == "sf" ? "dictation" : module, opts: opts)
            return
        }
        var failures = 0
        for file in opts.files {
            do {
                if module == "sf" { try await runSF(file: file, opts: opts) } else { try await runAnalyzer(file: file, module: module, opts: opts) }
            } catch {
                failures += 1
                emit(["event": "error", "file": file, "message": "\(error)"])
            }
        }
        emit(["event": "summary", "module": module, "peak_rss_bytes": peakRSS(), "failures": failures])
    }
}
