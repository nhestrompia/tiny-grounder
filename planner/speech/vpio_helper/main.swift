// vpio-helper: macOS voice-processing I/O for grounder-voice --listen --say (echo-cancelled mic + our own playback).
//
//   vpio-helper            (no arguments)
//
// stdin:  16 kHz mono s16le, the reply audio to play, in any chunk size (silence when nothing is playing is fine)
// stdout: 16 kHz mono s16le, the microphone after Apple's voice processing (echo cancellation against what this
//         process plays, noise suppression, AGC off), in 10 ms frames (160 samples); other apps' audio is ducked
//         as little as macOS allows (macOS 14+: AVAudioVoiceProcessingOtherAudioDuckingConfiguration .min)
// stderr: one JSON line {"ev":"ready",...} when running, or {"ev":"error","msg":...}
//
// The reply is played through the same AVAudioEngine whose input node has voice processing on, which is what gives
// the canceller its reference. Nothing is written to disk. Build: ./build.sh (swiftc, no other dependencies).
import AVFoundation
import Foundation

let rate: Double = 16000
let frame: AVAudioFrameCount = 160
let fmt16 = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: rate, channels: 1, interleaved: false)!

func fail(_ msg: String) -> Never {
    FileHandle.standardError.write("{\"ev\":\"error\",\"msg\":\"\(msg)\"}\n".data(using: .utf8)!)
    exit(1)
}

let engine = AVAudioEngine()
let input = engine.inputNode
do {
    try input.setVoiceProcessingEnabled(true)
} catch {
    fail("voice processing unavailable: \(error.localizedDescription)")
}
input.isVoiceProcessingAGCEnabled = false
// other apps' audio (the user's music, a call): duck it as little as voice processing allows. The default ducks
// everything else on the Mac hard while the voice-processing unit runs.
var ducking = "default"
if #available(macOS 14.0, *) {
    input.voiceProcessingOtherAudioDuckingConfiguration =
        AVAudioVoiceProcessingOtherAudioDuckingConfiguration(enableAdvancedDucking: false, duckingLevel: .min)
    ducking = "min"
}

let player = AVAudioPlayerNode()
engine.attach(player)
engine.connect(player, to: engine.mainMixerNode, format: fmt16)

// capture: the voice-processed input, converted to 16 kHz mono, out in 10 ms frames
let inFmt = input.outputFormat(forBus: 0)
guard let conv = AVAudioConverter(from: inFmt, to: fmt16) else { fail("no converter from \(inFmt)") }
var pending = [Int16]()
let out = FileHandle.standardOutput
let outLock = NSLock()
input.installTap(onBus: 0, bufferSize: 1024, format: inFmt) { buf, _ in
    let cap = AVAudioFrameCount(Double(buf.frameLength) * rate / inFmt.sampleRate) + 32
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

do {
    try engine.start()
} catch {
    fail("engine start: \(error.localizedDescription)")
}
player.play()
FileHandle.standardError.write("{\"ev\":\"ready\",\"input_rate\":\(inFmt.sampleRate),\"vpio\":true,\"aec\":\"system\",\"ducking\":\"\(ducking)\"}\n".data(using: .utf8)!)

// playback: whatever arrives on stdin is scheduled in order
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
    player.scheduleBuffer(buf, completionHandler: nil)
}
engine.stop()
