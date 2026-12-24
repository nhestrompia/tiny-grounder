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
//   {"event":"final","file":ID,"t":...,"text":...}
//   {"event":"error","file":ID,"message":...}
//   {"event":"summary","module":...,"peak_rss_bytes":...,"utterances":...}
// "t" is seconds since the utterance's "B" message, on this process's clock.
import AVFoundation
import Foundation
import Speech

enum StreamMsg {
    case begin(String)
    case audio(Data)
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
                let d = h.availableData
                if d.isEmpty { break }
                cont.yield(.audio(d))
            }
            cont.yield(.end)
            cont.yield(.eof)
            cont.finish()
            return
        }
        while true {
            guard let hdr = readExactly(h, 5) else { break }
            let type = hdr[hdr.startIndex]
            let len = hdr.subdata(in: (hdr.startIndex + 1)..<(hdr.startIndex + 5)).withUnsafeBytes { $0.loadUnaligned(as: UInt32.self) }
            let n = Int(UInt32(littleEndian: len))
            guard let payload = n > 0 ? readExactly(h, n) : Data() else { break }
            switch type {
            case UInt8(ascii: "B"): cont.yield(.begin(String(decoding: payload, as: UTF8.self)))
            case UInt8(ascii: "A"): cont.yield(.audio(payload))
            case UInt8(ascii: "E"): cont.yield(.end)
            default: break
            }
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

    static func prepare(module: String, locale: String) async throws -> LiveSession {
        let s = LiveSession()
        let requested = Locale(identifier: locale)
        let mod: any SpeechModule
        if module == "speech" {
            guard let loc = await SpeechTranscriber.supportedLocale(equivalentTo: requested) else {
                throw NSError(domain: "speechcli", code: 10, userInfo: [NSLocalizedDescriptionKey: "locale unsupported by SpeechTranscriber"])
            }
            let t = SpeechTranscriber(locale: loc, transcriptionOptions: [], reportingOptions: [.volatileResults], attributeOptions: [])
            mod = t
            s.results = Task { for try await r in t.results { s.onResult(plain(r.text), isFinal: r.isFinal) } }
        } else {
            guard let loc = await DictationTranscriber.supportedLocale(equivalentTo: requested) else {
                throw NSError(domain: "speechcli", code: 11, userInfo: [NSLocalizedDescriptionKey: "locale unsupported by DictationTranscriber"])
            }
            let t = DictationTranscriber(locale: loc, contentHints: [.shortForm], transcriptionOptions: [.punctuation],
                                         reportingOptions: [.volatileResults], attributeOptions: [])
            mod = t
            s.results = Task { for try await r in t.results { s.onResult(plain(r.text), isFinal: r.isFinal) } }
        }
        if let req = try await AssetInventory.assetInstallationRequest(supporting: [mod]) {
            try await req.downloadAndInstall()
        }
        guard let format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [mod]) else {
            throw NSError(domain: "speechcli", code: 12, userInfo: [NSLocalizedDescriptionKey: "no audio format"])
        }
        s.format = format
        if format != s.source { s.converter = AVAudioConverter(from: s.source, to: format) }
        s.analyzer = SpeechAnalyzer(modules: [mod])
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
}

func runStream(module: String, opts: Options) async {
    let messages = startStdinReader(raw: opts.raw, id: opts.id)
    var utterances = 0
    var next: LiveSession? = nil
    var nextError: String? = nil

    func prewarm() async {
        let ts = now()
        do {
            next = try await LiveSession.prepare(module: module, locale: opts.locale)
            nextError = nil
            emit(["event": "ready", "prepare_s": now() - ts, "module": module,
                  "format": next.map { "\($0.format.commonFormat.rawValue) \($0.format.sampleRate) Hz x\($0.format.channelCount) converter=\($0.converter != nil)" } ?? ""])
        } catch {
            next = nil
            nextError = "\(error)"
            emit(["event": "error", "file": "", "message": "prepare failed: \(error)"])
        }
    }

    await prewarm()
    var cur: LiveSession? = nil
    var curId = ""
    var curT0 = 0.0

    func end() async {
        guard let s = cur else { return }
        let tEnd = now() - curT0
        emit(["event": "end_audio", "file": curId, "t": tEnd])
        do {
            let text = try await s.finish()
            emit(["event": "final", "file": curId, "t": now() - curT0, "text": text])
        } catch {
            emit(["event": "error", "file": curId, "message": "\(error)"])
        }
        cur = nil
        utterances += 1
        await prewarm()  // the next utterance starts on an already prepared recognizer
    }

    for await msg in messages {
        switch msg {
        case .begin(let id):
            if cur != nil { await end() }
            if next == nil { await prewarm() }
            guard let s = next else {
                emit(["event": "error", "file": id, "message": nextError ?? "no recognizer"])
                continue
            }
            next = nil
            curId = id
            curT0 = now()
            s.lock.withLock { s.id = id; s.t0 = curT0 }
            cur = s
            emit(["event": "start", "file": id, "module": module])
        case .audio(let d):
            cur?.push(d)
        case .end:
            await end()
        case .eof:
            await end()
        }
    }
    emit(["event": "summary", "module": module, "peak_rss_bytes": peakRSS(), "utterances": utterances])
}
