// vpio-helper: macOS voice-processing I/O for grounder-voice --listen --say (echo-cancelled mic + our own playback).
//
//   vpio-helper            run (opens the microphone and the speakers)
//   vpio-helper --probe    print the default devices as one {"ev":"diag"} line and exit (opens nothing)
//
// stdin:  16 kHz mono s16le, the reply audio to play, in any chunk size (silence when nothing is playing is fine)
// stdout: 16 kHz mono s16le, the microphone after Apple's voice processing (echo cancellation against what this
//         process plays, noise suppression, AGC off), in 10 ms frames (160 samples); other apps' audio is ducked
//         as little as macOS allows (macOS 14+: AVAudioVoiceProcessingOtherAudioDuckingConfiguration .min)
// stderr: JSON lines. {"ev":"diag",...} lines first (the default devices, then each graph tried: its formats, and
//         the step and error code when it failed), then one {"ev":"ready",...} when running or {"ev":"error",...}
//         when every graph failed; later {"ev":"notice",...} lines (a device change and the restart).
//
// Voice processing turns the engine's input and output into one duplex unit. Its client-side input format (what the
// input node gives us) and output format (what the main mixer feeds the output node) must match, or the unit fails
// to initialise with kAudioUnitErr_FailedInitialization (-10875, "client-side input and output formats do not
// match"). The graph below is Apple's UsingVoiceProcessing shape: enable voice processing while the engine is stopped,
// then connect mainMixer -> output and install the input tap with one explicit mono format at the voice-processing
// rate. Two fallbacks follow (the input node's own format on both sides; the old implicit graph). The reply is
// played through the same engine, which is what gives the canceller its reference. Nothing is written to disk.
// Build: ./build.sh (swiftc, no other dependencies).
import AVFoundation
import CoreAudio
import Foundation

let rate: Double = 16000
let frame: AVAudioFrameCount = 160
let fmt16 = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: rate, channels: 1, interleaved: false)!

func emit(_ obj: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]) else { return }
    FileHandle.standardError.write(data + "\n".data(using: .utf8)!)
}

// MARK: default devices (CoreAudio property reads only: nothing is opened)

func prop<T>(_ obj: AudioObjectID, _ sel: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope,
             _ initial: T) -> T? {
    var addr = AudioObjectPropertyAddress(mSelector: sel, mScope: scope, mElement: kAudioObjectPropertyElementMain)
    var value = initial
    var size = UInt32(MemoryLayout<T>.size)
    let status = withUnsafeMutablePointer(to: &value) { AudioObjectGetPropertyData(obj, &addr, 0, nil, &size, $0) }
    return status == noErr ? value : nil
}

func channels(_ dev: AudioObjectID, _ scope: AudioObjectPropertyScope) -> Int {
    var addr = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyStreamConfiguration, mScope: scope,
                                          mElement: kAudioObjectPropertyElementMain)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(dev, &addr, 0, nil, &size) == noErr, size > 0 else { return 0 }
    let raw = UnsafeMutableRawPointer.allocate(byteCount: Int(size), alignment: MemoryLayout<AudioBufferList>.alignment)
    defer { raw.deallocate() }
    guard AudioObjectGetPropertyData(dev, &addr, 0, nil, &size, raw) == noErr else { return 0 }
    let list = UnsafeMutableAudioBufferListPointer(raw.assumingMemoryBound(to: AudioBufferList.self))
    return list.reduce(0) { $0 + Int($1.mNumberChannels) }
}

func fourcc(_ v: UInt32) -> String {
    let bytes = [24, 16, 8, 0].map { UInt8((v >> UInt32($0)) & 0xff) }
    return bytes.allSatisfy { $0 >= 32 && $0 < 127 } ? String(bytes: bytes, encoding: .ascii) ?? "\(v)" : "\(v)"
}

func device(input: Bool) -> [String: Any] {
    let sel = input ? kAudioHardwarePropertyDefaultInputDevice : kAudioHardwarePropertyDefaultOutputDevice
    guard let id = prop(AudioObjectID(kAudioObjectSystemObject), sel, kAudioObjectPropertyScopeGlobal,
                        AudioDeviceID(0)), id != 0 else { return ["id": 0] }
    let scope = input ? kAudioDevicePropertyScopeInput : kAudioDevicePropertyScopeOutput
    var d: [String: Any] = ["id": Int(id), "channels": channels(id, scope)]
    var name: Unmanaged<CFString>?
    var addr = AudioObjectPropertyAddress(mSelector: kAudioObjectPropertyName, mScope: kAudioObjectPropertyScopeGlobal,
                                          mElement: kAudioObjectPropertyElementMain)
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    if AudioObjectGetPropertyData(id, &addr, 0, nil, &size, &name) == noErr, let n = name {
        d["name"] = n.takeRetainedValue() as String
    }
    if let sr = prop(id, kAudioDevicePropertyNominalSampleRate, kAudioObjectPropertyScopeGlobal, Float64(0)) {
        d["rate"] = sr
    }
    if let t = prop(id, kAudioDevicePropertyTransportType, kAudioObjectPropertyScopeGlobal, UInt32(0)) {
        d["transport"] = fourcc(t)
    }
    return d
}

func devices() -> [String: Any] {
    let i = device(input: true), o = device(input: false)
    return ["ev": "diag", "step": "devices", "input_device": i, "output_device": o,
            "same_device": (i["id"] as? Int) == (o["id"] as? Int),
            "os": ProcessInfo.processInfo.operatingSystemVersionString]
}

func desc(_ f: AVAudioFormat) -> [String: Any] {
    ["rate": f.sampleRate, "ch": Int(f.channelCount), "interleaved": f.isInterleaved,
     "common": Int(f.commonFormat.rawValue)]
}

if CommandLine.arguments.contains("--probe") {
    emit(devices())
    exit(0)
}

// MARK: the graph

/// A graph to try. ``voice`` is the client format on both sides of the voice-processing unit (mainMixer -> output
/// and the input tap): "mono" = mono float at the voice-processing rate (Apple's sample), "input" = whatever the
/// input node offers after voice processing is on, "implicit" = no explicit output connection (the old graph).
enum Voice: String { case mono, input, implicit }

var monoInput = false  // the last graph's input node offered mono after voice processing was on

struct Failed: Error {
    let step: String
    let error: Error?
    let note: String
}

final class Duplex {
    let engine = AVAudioEngine()
    let player = AVAudioPlayerNode()
    var tapFmt: AVAudioFormat = fmt16
    var info: [String: Any] = [:]

    /// Builds and starts the graph; throws ``Failed`` with the step that failed. Emits one diag line either way.
    init(_ voice: Voice, onCapture: @escaping (AVAudioPCMBuffer, AVAudioConverter) -> Void) throws {
        var step = "setup"
        info = ["ev": "diag", "step": "graph", "graph": voice.rawValue]
        do {
            let input = engine.inputNode
            let output = engine.outputNode  // the output side exists before voice processing is switched on
            let mixer = engine.mainMixerNode
            engine.attach(player)
            info["output_hw_before"] = desc(output.outputFormat(forBus: 0))
            info["input_hw_before"] = desc(input.inputFormat(forBus: 0))
            step = "enable voice processing"
            try input.setVoiceProcessingEnabled(true)  // the engine is stopped: it has never run
            input.isVoiceProcessingAGCEnabled = false
            // other apps' audio (the user's music, a call): duck it as little as voice processing allows. The
            // default ducks everything else on the Mac hard while the voice-processing unit runs.
            info["ducking"] = "default"
            if #available(macOS 14.0, *) {
                input.voiceProcessingOtherAudioDuckingConfiguration =
                    AVAudioVoiceProcessingOtherAudioDuckingConfiguration(enableAdvancedDucking: false, duckingLevel: .min)
                info["ducking"] = "min"
            }
            let vpIn = input.outputFormat(forBus: 0)
            monoInput = vpIn.channelCount == 1
            info["input_hw"] = desc(input.inputFormat(forBus: 0))
            info["input_client"] = desc(vpIn)
            info["output_hw"] = desc(output.outputFormat(forBus: 0))
            info["vp_input"] = input.isVoiceProcessingEnabled
            info["vp_output"] = output.isVoiceProcessingEnabled
            step = "format"
            guard vpIn.sampleRate > 0, vpIn.channelCount > 0 else {
                throw Failed(step: step, error: nil, note: "the input node has no format (no microphone?)")
            }
            switch voice {
            case .mono:
                guard let f = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: vpIn.sampleRate, channels: 1,
                                            interleaved: false) else {
                    throw Failed(step: step, error: nil, note: "no mono format at \(vpIn.sampleRate) Hz")
                }
                tapFmt = f
            case .input, .implicit:
                tapFmt = vpIn
            }
            step = "connect"
            if voice != .implicit {
                engine.connect(mixer, to: output, format: tapFmt)
            }
            engine.connect(player, to: mixer, format: fmt16)
            info["output_client"] = desc(output.inputFormat(forBus: 0))
            info["tap"] = desc(tapFmt)
            // before the steps an AVAudioEngine exception could abort: the formats reach stderr even then
            emit(info.merging(["step": "graph-formats"]) { _, new in new })
            step = "converter"
            guard let conv = AVAudioConverter(from: tapFmt, to: fmt16) else {
                throw Failed(step: step, error: nil, note: "no converter from the tap format")
            }
            step = "tap"
            input.installTap(onBus: 0, bufferSize: 1024, format: tapFmt) { buf, _ in onCapture(buf, conv) }
            step = "prepare"
            engine.prepare()
            step = "start"
            try engine.start()
            player.play()
            info["ok"] = true
            emit(info)
        } catch {
            let f = error as? Failed ?? Failed(step: step, error: error, note: "")
            info["ok"] = false
            info["failed_step"] = f.step
            if let e = f.error as NSError? {
                info["code"] = e.code
                info["domain"] = e.domain
                info["msg"] = e.localizedDescription
            } else {
                info["msg"] = f.note
            }
            emit(info)
            teardown()
            throw f
        }
    }

    func teardown() {
        engine.stop()
        engine.inputNode.removeTap(onBus: 0)
        try? engine.inputNode.setVoiceProcessingEnabled(false)  // release the voice-processing aggregate device
    }
}

/// The graphs to try in order: explicit mono first, the input's own format next when it is not mono, then the old
/// implicit graph.
let graphs: [Voice] = [.mono, .input, .implicit]

// capture: the voice-processed input, converted to 16 kHz mono, out in 10 ms frames
var pending = [Int16]()
let out = FileHandle.standardOutput
let outLock = NSLock()

func capture(_ buf: AVAudioPCMBuffer, _ conv: AVAudioConverter) {
    let cap = AVAudioFrameCount(Double(buf.frameLength) * rate / buf.format.sampleRate) + 32
    guard let dst = AVAudioPCMBuffer(pcmFormat: fmt16, frameCapacity: cap) else { return }
    var fed = false
    var err: NSError?
    conv.convert(to: dst, error: &err) { _, status in
        if fed { status.pointee = .noDataNow; return nil }
        fed = true
        status.pointee = .haveData
        return buf
    }
    guard err == nil, let ch = dst.floatChannelData?[0] else { return }
    outLock.lock()
    for i in 0..<Int(dst.frameLength) {
        pending.append(Int16(max(-1, min(1, ch[i])) * 32767))
    }
    while pending.count >= Int(frame) {
        let chunk = Array(pending[0..<Int(frame)])
        pending.removeFirst(Int(frame))
        chunk.withUnsafeBufferPointer { out.write(Data(buffer: $0)) }
    }
    outLock.unlock()
}

/// Tries each graph in turn; returns the running one and its name, or nil when every graph failed (each failure
/// is on stderr as a diag line).
func open() -> (Duplex, Voice)? {
    monoInput = false
    for voice in graphs {
        if voice == .input && monoInput { continue }  // the input node is mono already: "input" would be "mono" again
        if let d = try? Duplex(voice, onCapture: capture) { return (d, voice) }
    }
    return nil
}

emit(devices())
guard let opened = open() else {
    emit(["ev": "error", "msg": "engine start: every voice-processing graph failed (see the diag lines)",
          "failed_step": "start"])
    exit(1)
}
var current = opened.0
let voice = opened.1
let currentLock = NSLock()

// A device change (headphones in or out, a new default output) stops the engine: rebuild the graph on the new
// devices. If nothing starts any more, exit so the caller sees the capture end.
var observer: NSObjectProtocol?
func watch(_ d: Duplex) {
    if let o = observer { NotificationCenter.default.removeObserver(o) }
    observer = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: d.engine,
                                                      queue: nil) { _ in
        DispatchQueue.main.async {
            emit(["ev": "notice", "msg": "audio configuration changed: restarting voice processing"])
            currentLock.lock()
            current.teardown()
            currentLock.unlock()
            emit(devices())
            guard let reopened = open() else {
                emit(["ev": "error", "msg": "restart after a device change failed"])
                exit(3)
            }
            let (next, v) = reopened
            currentLock.lock()
            current = next
            currentLock.unlock()
            watch(next)
            emit(["ev": "notice", "msg": "voice processing restarted", "graph": v.rawValue])
        }
    }
}
watch(current)

var ready: [String: Any] = ["ev": "ready", "vpio": true, "aec": "system", "graph": voice.rawValue,
                            "input_rate": current.tapFmt.sampleRate]
ready["ducking"] = current.info["ducking"] ?? "default"
emit(ready)

// playback: whatever arrives on stdin is scheduled in order (a reader thread; the main queue handles restarts)
Thread {
    let stdin = FileHandle.standardInput
    while true {
        let data = stdin.readData(ofLength: Int(frame) * 2 * 4)  // up to 40 ms at a time
        if data.isEmpty { break }
        let n = data.count / 2
        guard n > 0, let buf = AVAudioPCMBuffer(pcmFormat: fmt16, frameCapacity: AVAudioFrameCount(n)) else { continue }
        buf.frameLength = AVAudioFrameCount(n)
        data.withUnsafeBytes { raw in
            let s = raw.bindMemory(to: Int16.self)
            for i in 0..<n { buf.floatChannelData![0][i] = Float(s[i]) / 32768 }
        }
        currentLock.lock()
        let p = current.player
        currentLock.unlock()
        p.scheduleBuffer(buf, completionHandler: nil)
    }
    currentLock.lock()
    current.teardown()
    currentLock.unlock()
    exit(0)
}.start()
dispatchMain()
