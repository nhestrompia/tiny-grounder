// Live streaming from stdin.
//
// Audio format: 16 kHz, mono, signed 16-bit little-endian PCM.
//
// Framed mode (default; one persistent process, many utterances). Each message is
//   1 byte type | 4 bytes little-endian payload length | payload
// with types
//   "B" begin an utterance (payload: UTF-8 utterance id)
//   "A" audio (payload: int16 PCM samples)
//   "E" end of the utterance (push-to-talk release; empty payload)
//   "C" contextual strings for the next utterance (UTF-8, one string per line; empty clears them).
//       Send it before "B". The strings apply to that utterance only.
// EOF on stdin ends the current utterance, if any, then exits after a "summary" line.
//
// Raw mode (`--raw [--id NAME]`): stdin is bare int16 PCM for one utterance, and EOF is
// push-to-talk end.
//
// Events, one JSON object per line, flushed as they happen:
//   {"event":"ready","prepare_s":...}              a recognizer is prepared for the next utterance
//   {"event":"start","file":ID,"module":...}
//   {"event":"partial","file":ID,"t":...,"text":...,"stable":...}
//   {"event":"end_audio","file":ID,"t":...}
//   {"event":"final","file":ID,"t":...,"text":...,"finalize_s":...,"rss_bytes":...}
//   {"event":"error","file":ID,"message":...}
//   {"event":"summary","module":...,"peak_rss_bytes":...,"utterances":...}
// "t" is seconds since the utterance's "B" message, on this process's clock.
import AVFoundation
import Foundation
import Speech

enum StreamMsg {
    case begin(String)
    case audio(Data)
    case context([String])
    case end
    case eof
}

func readExactly(_ h: FileHandle, _ n: Int) -> Data? {
    var out = Data()
    while out.count < n {
        let d = h.readData(ofLength: n - out.count)
        if d.isEmpty { return nil }
        out.append(d)
    }
    return out
}

func startStdinReader(raw: Bool, id: String) -> AsyncStream<StreamMsg> {
    let (stream, cont) = AsyncStream<StreamMsg>.makeStream(bufferingPolicy: .unbounded)
    Thread.detachNewThread {
        let h = FileHandle.standardInput
        if raw {
            cont.yield(.begin(id))
            while true {
                // This thread has no run loop pool: drain Foundation's autoreleased buffers per read.
                let d: Data = autoreleasepool { h.availableData }
                if d.isEmpty { break }
                cont.yield(.audio(d))
            }
            cont.yield(.end)
            cont.yield(.eof)
            cont.finish()
            return
        }
        while true {
            let msg: StreamMsg?? = autoreleasepool {
                guard let hdr = readExactly(h, 5) else { return nil }
                let type = hdr[hdr.startIndex]
                let len = hdr.subdata(in: (hdr.startIndex + 1)..<(hdr.startIndex + 5)).withUnsafeBytes { $0.loadUnaligned(as: UInt32.self) }
                let n = Int(UInt32(littleEndian: len))
                guard let payload = n > 0 ? readExactly(h, n) : Data() else { return nil }
                switch type {
                case UInt8(ascii: "B"): return .some(.begin(String(decoding: payload, as: UTF8.self)))
                case UInt8(ascii: "A"): return .some(.audio(payload))
                case UInt8(ascii: "E"): return .some(.end)
                case UInt8(ascii: "C"):
                    let lines = String(decoding: payload, as: UTF8.self).split(separator: "\n").map(String.init)
                    return .some(.context(lines))
                default: return .some(nil)
                }
            }
            guard let m = msg else { break }
            if let m { cont.yield(m) }
        }
        cont.yield(.eof)
        cont.finish()
    }
    return stream
}

/// One prepared recognizer: transcriber + analyzer, started on an input stream, waiting for audio.
final class LiveSession {
    var id = ""
    var t0 = 0.0
    var finalized = ""
    var volatile = ""
    let lock = NSLock()
    var analyzer: SpeechAnalyzer!
    var input: AsyncStream<AnalyzerInput>.Continuation!
    var results: Task<Void, Error>!
    var format: AVAudioFormat!
    var converter: AVAudioConverter?
    let source = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!
    var samples = 0

    func text() -> String { lock.withLock { (finalized + volatile).trimmingCharacters(in: .whitespaces) } }

    func onResult(_ s: String, isFinal: Bool) {
        let combined: String = lock.withLock {
            if isFinal { finalized += s; volatile = "" } else { volatile = s }
            return (finalized + volatile).trimmingCharacters(in: .whitespaces)
        }
        let (fid, start) = lock.withLock { (id, t0) }
        emit(["event": "partial", "file": fid, "t": now() - start, "text": combined, "stable": isFinal])
    }

    static func prepare(module: String, locale: String, retention: String = "default",
                        context: [String] = []) async throws -> LiveSession {
        let s = LiveSession()
        let requested = Locale(identifier: locale)
        let mod: any SpeechModule
        if module == "speech" {
            guard let loc = await SpeechTranscriber.supportedLocale(equivalentTo: requested) else {
                throw NSError(domain: "speechcli", code: 10, userInfo: [NSLocalizedDescriptionKey: "locale unsupported by SpeechTranscriber"])
            }
            let t = SpeechTranscriber(locale: loc, transcriptionOptions: [], reportingOptions: [.volatileResults], attributeOptions: [])
            mod = t
            s.results = Task { [weak s] in for try await r in t.results { s?.onResult(plain(r.text), isFinal: r.isFinal) } }
        } else {
            guard let loc = await DictationTranscriber.supportedLocale(equivalentTo: requested) else {
                throw NSError(domain: "speechcli", code: 11, userInfo: [NSLocalizedDescriptionKey: "locale unsupported by DictationTranscriber"])
            }
            let t = DictationTranscriber(locale: loc, contentHints: [.shortForm], transcriptionOptions: [.punctuation],
                                         reportingOptions: [.volatileResults], attributeOptions: [])
            mod = t
            s.results = Task { [weak s] in for try await r in t.results { s?.onResult(plain(r.text), isFinal: r.isFinal) } }
        }
        if let req = try await AssetInventory.assetInstallationRequest(supporting: [mod]) {
            try await req.downloadAndInstall()
        }
        guard let format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [mod]) else {
            throw NSError(domain: "speechcli", code: 12, userInfo: [NSLocalizedDescriptionKey: "no audio format"])
        }
        s.format = format
        if format != s.source { s.converter = AVAudioConverter(from: s.source, to: format) }
        s.analyzer = SpeechAnalyzer(modules: [mod], options: analyzerOptions(retention))
        try await applyContext(context, to: s.analyzer)
        try await s.analyzer.prepareToAnalyze(in: format)
        let (stream, cont) = AsyncStream<AnalyzerInput>.makeStream(bufferingPolicy: .unbounded)
        s.input = cont
        try await s.analyzer.start(inputSequence: stream)
        return s
    }

    func push(_ data: Data) {
        let frames = AVAudioFrameCount(data.count / 2)
        guard frames > 0, let buf = AVAudioPCMBuffer(pcmFormat: source, frameCapacity: frames) else { return }
        buf.frameLength = frames
        data.withUnsafeBytes { raw in
            memcpy(buf.int16ChannelData![0], raw.baseAddress!, Int(frames) * 2)
        }
        samples += Int(frames)
        guard let conv = converter else {
            input.yield(AnalyzerInput(buffer: buf))
            return
        }
        let cap = AVAudioFrameCount(Double(frames) * format.sampleRate / source.sampleRate) + 64
        guard let out = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: cap) else { return }
        var given = false
        var err: NSError?
        conv.convert(to: out, error: &err) { _, status in
            if given { status.pointee = .noDataNow; return nil }
            given = true
            status.pointee = .haveData
            return buf
        }
        if err == nil, out.frameLength > 0 { input.yield(AnalyzerInput(buffer: out)) }
    }

    func finish() async throws -> String {
        input.finish()
        try await analyzer.finalizeAndFinishThroughEndOfInput()
        try await results.value
        return text()
    }

    /// Drop the analyzer, its input stream and the results task so nothing outlives the utterance.
    func release() {
        input = nil
        results = nil
        analyzer = nil
        converter = nil
    }
}

func runStream(module: String, opts: Options) async {
    let messages = startStdinReader(raw: opts.raw, id: opts.id)
    let atBegin = opts.prepare == "at-begin"
    var utterances = 0
    var next: LiveSession? = nil
    var nextError: String? = nil
    var pendingContext: [String] = opts.context

    func prepare(context: [String]) async -> LiveSession? {
        let ts = now()
        do {
            let s = try await LiveSession.prepare(module: module, locale: opts.locale, retention: opts.retention, context: context)
            nextError = nil
            emit(["event": "ready", "prepare_s": now() - ts, "module": module, "prepare": opts.prepare,
                  "retention": opts.retention, "context_n": context.count,
                  "format": "\(s.format.commonFormat.rawValue) \(s.format.sampleRate) Hz x\(s.format.channelCount) converter=\(s.converter != nil)"])
            return s
        } catch {
            nextError = "\(error)"
            emit(["event": "error", "file": "", "message": "prepare failed: \(error)"])
            return nil
        }
    }

    if atBegin {
        // Nothing is prepared ahead; still report readiness so callers can start.
        emit(["event": "ready", "prepare_s": 0.0, "module": module, "prepare": opts.prepare, "retention": opts.retention])
    } else {
        next = await prepare(context: [])
    }
    var cur: LiveSession? = nil
    var curId = ""
    var curT0 = 0.0

    func end() async {
        guard let s = cur else { return }
        let tEnd = now() - curT0
        emit(["event": "end_audio", "file": curId, "t": tEnd])
        do {
            let text = try await s.finish()
            emit(["event": "final", "file": curId, "t": now() - curT0, "text": text, "finalize_s": now() - curT0 - tEnd,
                  "rss_bytes": currentRSS()])
        } catch {
            emit(["event": "error", "file": curId, "message": "\(error)"])
        }
        s.release()
        cur = nil
        utterances += 1
        if atBegin {
            emit(["event": "ready", "prepare_s": 0.0, "module": module, "prepare": opts.prepare])
        } else {
            next = await prepare(context: [])  // the next utterance starts on an already prepared recognizer
        }
    }

    for await msg in messages {
        switch msg {
        case .context(let strings):
            pendingContext = strings
        case .begin(let id):
            if cur != nil { await end() }
            let context = pendingContext
            pendingContext = opts.context
            curT0 = now()  // "t" counts from B, so preparation at B shows up in every latency
            var s: LiveSession?
            if atBegin {
                s = await prepare(context: context)
            } else {
                if next == nil { next = await prepare(context: []) }
                s = next
                next = nil
                if let s, !context.isEmpty {
                    let tc = now()
                    do {
                        try await applyContext(context, to: s.analyzer)
                        emit(["event": "context", "file": id, "n": context.count, "seconds": now() - tc])
                    } catch {
                        emit(["event": "error", "file": "", "message": "setContext failed: \(error)"])
                    }
                }
            }
            guard let s else {
                emit(["event": "error", "file": id, "message": nextError ?? "no recognizer"])
                continue
            }
            curId = id
            s.lock.withLock { s.id = id; s.t0 = curT0 }
            cur = s
            emit(["event": "start", "file": id, "module": module, "context_n": context.count])
        case .audio(let d):
            cur?.push(d)
        case .end:
            await end()
        case .eof:
            await end()
        }
    }
    emit(["event": "summary", "module": module, "peak_rss_bytes": peakRSS(), "rss_bytes": currentRSS(), "utterances": utterances])
}
