// va-listen: the microphone and hotkey side of a session. The only process that opens the mic.
//
//   va-listen <folder for clips>
//
// stdout, one JSON object per line:
//   {"ready": true}                          started; mic closed until "listen"
//   {"key": "toggle"}                        Right Option tapped alone (start or end a session)
//   {"speaking": true|false}                 someone started or stopped talking
//   {"clip": "/path/clip-3.wav", "secs": 2.1, "speech": 0.93}
//        one utterance, 16 kHz mono 16-bit, cut at a pause. "speech" is how sure Apple's on-device
//        sound classifier is that it was speech (not music, typing, dishes): the caller drops low ones.
//   {"mic": "on"|"off"} / {"error": "..."}
// stdin, one word per line: listen, mute, quit.
//
//   va-listen <folder> --file speech.aiff     runs a recording through the same path and exits
//                                            (tests: no microphone, no room)
//
// Splitting speech at pauses: energy against a noise floor that follows the room, with
// hysteresis, ~0.4 s of audio kept from before speech starts (so the first word is whole),
// and a cut after ~0.8 s of quiet. Transcription happens elsewhere (Handy's model).
import AppKit
import AVFoundation
import Foundation
import SoundAnalysis

setvbuf(stdout, nil, _IOLBF, 0)

let emitLock = NSLock()

func emit(_ d: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: d), let s = String(data: data, encoding: .utf8) {
        emitLock.lock(); print(s); emitLock.unlock()   // one whole JSON line at a time, from any thread
    }
}

let outDir = URL(fileURLWithPath: CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : NSTemporaryDirectory())
try? FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)

let RATE = 16000.0
let FRAME = 480            // 30 ms
let PREROLL = 14           // frames kept from before speech starts (~0.42 s)
let START_RUN = 3          // loud frames in a row that start an utterance (~90 ms)
let END_RUN = 27           // quiet frames in a row that end it (~0.8 s)
let MIN_VOICED = 10        // shorter than ~0.3 s of voice is a click or a cough
let MAX_FRAMES = 500       // 15 s: cut a very long utterance anyway
let MIN_LOUD: Float = 0.006   // about -44 dBFS: quieter than this is never speech
let DEBUG = ProcessInfo.processInfo.environment["VA_LISTEN_DEBUG"] != nil
var dbgN = 0

/// Apple's built-in sound classifier (SoundAnalysis): speech confidence per ~1 s window.
final class SpeechScore: NSObject, SNResultsObserving {
    let lock = NSLock()
    var windows: [(Double, Double, Double)] = []   // start s, end s, speech confidence

    func request(_ request: SNRequest, didProduce result: SNResult) {
        guard let c = result as? SNClassificationResult else { return }
        let sp = c.classification(forIdentifier: "speech")?.confidence ?? 0
        let t0 = c.timeRange.start.seconds
        lock.lock()
        windows.append((t0, t0 + c.timeRange.duration.seconds, sp))
        if windows.count > 200 { windows.removeFirst(windows.count - 200) }
        lock.unlock()
    }

    /// Mean speech confidence of the windows inside [a, b] seconds; nil when none has arrived.
    func score(_ a: Double, _ b: Double) -> Double? {
        lock.lock(); defer { lock.unlock() }
        let w = windows.filter { $0.1 > a + 0.2 && $0.0 < b - 0.2 }
        if w.isEmpty { return nil }
        return w.map { $0.2 }.max()! * 0.5 + w.map { $0.2 }.reduce(0, +) / Double(w.count) * 0.5
    }
}

let speech = SpeechScore()

final class Segmenter {
    var pos = 0                 // samples fed since the mic opened, to place a clip on the classifier's clock
    var clipStart = 0
    var floor: Float = 0.003
    var history: [Float] = []   // the last ~5 s of frame levels: the room's floor is their 10th percentile
    var warm = 0                // frames since the mic opened: the first ~0.4 s only learns the room
    var ring: [[Float]] = []
    var clip: [[Float]] = []
    var inSpeech = false
    var loudRun = 0
    var quietRun = 0
    var voiced = 0
    var count = 0

    func reset() {
        ring = []; clip = []; inSpeech = false; loudRun = 0; quietRun = 0; voiced = 0
    }

    func restart() { reset(); history = []; warm = 0; pos = 0 }

    func learn(_ rms: Float) {
        history.append(rms)
        if history.count > 166 { history.removeFirst() }
        if history.count % 5 == 0 || history.count < 20 {
            let sorted = history.sorted()
            floor = max(sorted[sorted.count / 10], 0.0005)
        }
    }

    func feed(_ f: [Float]) {
        var sum: Float = 0
        for x in f { sum += x * x }
        let rms = (sum / Float(f.count)).squareRoot()
        pos += f.count
        learn(rms)
        if DEBUG { dbgN += 1; if dbgN % 5 == 0 { emit(["rms": Double(rms), "floor": Double(floor), "in": inSpeech]) } }
        warm += 1
        if warm < 14 { ring.append(f); if ring.count > PREROLL { ring.removeFirst() }; return }
        if !inSpeech {
            let loud = rms > max(floor * 2.5, MIN_LOUD)
            loudRun = loud ? loudRun + 1 : 0
            ring.append(f)
            if ring.count > PREROLL { ring.removeFirst() }
            if loudRun >= START_RUN {
                inSpeech = true
                clip = ring
                clipStart = pos - ring.count * FRAME
                ring = []
                voiced = loudRun
                quietRun = 0
                emit(["speaking": true])
            }
            return
        }
        clip.append(f)
        let voice = rms > max(floor * 1.6, MIN_LOUD * 0.7)   // hysteresis: easier to stay in than to start
        if voice { voiced += 1; quietRun = 0 } else { quietRun += 1 }
        if quietRun >= END_RUN || clip.count >= MAX_FRAMES {
            let frames = Array(clip.dropLast(max(0, quietRun - 7)))  // keep ~0.2 s of the tail
            let enough = voiced >= MIN_VOICED
            let a = Double(clipStart) / RATE, b = a + Double(frames.count * FRAME) / RATE
            reset()
            emit(["speaking": false])
            if enough { write(frames, a, b) }
        }
    }

    func write(_ frames: [[Float]], _ a: Double, _ b: Double) {
        count += 1
        let url = outDir.appendingPathComponent("clip-\(ProcessInfo.processInfo.processIdentifier)-\(count).wav")
        var pcm = Data()
        for f in frames {
            for x in f {
                var v = Int16(max(-1, min(1, x)) * 32767).littleEndian
                pcm.append(Data(bytes: &v, count: 2))
            }
        }
        var d = Data()
        func u32(_ v: UInt32) { var x = v.littleEndian; d.append(Data(bytes: &x, count: 4)) }
        func u16(_ v: UInt16) { var x = v.littleEndian; d.append(Data(bytes: &x, count: 2)) }
        d.append("RIFF".data(using: .ascii)!); u32(UInt32(36 + pcm.count)); d.append("WAVE".data(using: .ascii)!)
        d.append("fmt ".data(using: .ascii)!); u32(16); u16(1); u16(1); u32(UInt32(RATE)); u32(UInt32(RATE) * 2); u16(2); u16(16)
        d.append("data".data(using: .ascii)!); u32(UInt32(pcm.count)); d.append(pcm)
        do {
            try d.write(to: url)
            let secs = Double(frames.count * FRAME) / RATE
            let g = mic.gen
            // the classifier runs ~1 s behind: give it a moment to score the end of the clip, then
            // emit on q only if the session is still the same live one (not muted or restarted since)
            DispatchQueue.global().asyncAfter(deadline: .now() + 0.7) {
                mic.q.async {
                    guard mic.running, mic.gen == g else {
                        try? FileManager.default.removeItem(at: url)   // a clip from before a pause: discard
                        return
                    }
                    emit(["clip": url.path, "secs": secs, "speech": speech.score(a, b) ?? -1])
                }
            }
        } catch {
            emit(["error": "couldn't save a clip: \(error.localizedDescription)"])
        }
    }
}

final class Mic {
    let engine = AVAudioEngine()
    let seg = Segmenter()
    let q = DispatchQueue(label: "va-listen.audio")
    var pending: [Float] = []
    var converter: AVAudioConverter?
    let target = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: RATE, channels: 1, interleaved: false)!
    var on = false
    var running = false        // owned by q: true only between listen and mute. Gates all audio work.
    var gen = 0                // bumped on every mute, so a clip scheduled before it is not emitted after
    var analyzer: SNAudioStreamAnalyzer?
    var analyzed: AVAudioFramePosition = 0

    func start() {
        if on { return }
        let input = engine.inputNode
        let fmt = input.outputFormat(forBus: 0)
        if fmt.sampleRate == 0 || fmt.channelCount == 0 {
            emit(["error": "no microphone, or microphone access is off for this app"])
            return
        }
        converter = AVAudioConverter(from: fmt, to: target)
        analyzer = SNAudioStreamAnalyzer(format: target)
        analyzed = 0
        if let req = try? SNClassifySoundRequest(classifierIdentifier: .version1) {
            req.overlapFactor = 0.5
            try? analyzer?.add(req, withObserver: speech)
        }
        speech.lock.lock(); speech.windows = []; speech.lock.unlock()
        input.removeTap(onBus: 0)
        input.installTap(onBus: 0, bufferSize: 4096, format: fmt) { [weak self] buf, _ in self?.take(buf) }
        do {
            try engine.start()
            on = true
            q.sync { self.seg.restart(); self.running = true }  // fresh segmenter; open the gate
            emit(["mic": "on"])
        } catch {
            input.removeTap(onBus: 0)
            emit(["error": "couldn't open the microphone: \(error.localizedDescription)"])
        }
    }

    func stop() {
        if !on { return }
        on = false
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()   // closes the mic: macOS's orange dot goes away
        // Shut the gate and tear the analyzer down on q, where it is used, so no buffer already
        // queued is segmented and no clip is emitted after mute. gen++ voids any pending clip.
        q.async {
            self.running = false
            self.gen += 1
            self.analyzer?.completeAnalysis()
            self.analyzer = nil
            self.pending = []
            if self.seg.inSpeech { emit(["speaking": false]) }
            self.seg.restart()
        }
        emit(["mic": "off"])
    }

    /// Feeds a recording (any format) through the same converter, splitter and classifier.
    func runFile(_ path: String) {
        guard let file = try? AVAudioFile(forReading: URL(fileURLWithPath: path)) else {
            emit(["error": "can't read \(path)"]); exit(1)
        }
        let fmt = file.processingFormat
        q.sync { self.seg.restart(); self.running = true }   // tests feed take() directly: open the gate
        converter = AVAudioConverter(from: fmt, to: target)
        analyzer = SNAudioStreamAnalyzer(format: target)
        if let req = try? SNClassifySoundRequest(classifierIdentifier: .version1) {
            req.overlapFactor = 0.5
            try? analyzer?.add(req, withObserver: speech)
        }
        while file.framePosition < file.length {
            guard let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 4096) else { break }
            do { try file.read(into: buf, frameCount: 4096) } catch { break }
            if buf.frameLength == 0 { break }
            take(buf)
        }
        // two seconds of near-silence so the last utterance ends
        if let pad = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(fmt.sampleRate * 2)) {
            pad.frameLength = pad.frameCapacity
            for c in 0..<Int(fmt.channelCount) {
                if let ch = pad.floatChannelData?[c] { for i in 0..<Int(pad.frameLength) { ch[i] = Float.random(in: -0.0005...0.0005) } }
            }
            take(pad)
        }
        q.sync {}
        analyzer?.completeAnalysis()
        Thread.sleep(forTimeInterval: 1.0)
        exit(0)
    }

    func take(_ buf: AVAudioPCMBuffer) {
        guard let conv = converter else { return }
        let cap = AVAudioFrameCount(Double(buf.frameLength) * RATE / buf.format.sampleRate) + 32
        guard let out = AVAudioPCMBuffer(pcmFormat: target, frameCapacity: cap) else { return }
        var given = false
        var err: NSError?
        conv.convert(to: out, error: &err) { _, status in
            if given { status.pointee = .noDataNow; return nil }
            given = true
            status.pointee = .haveData
            return buf
        }
        guard err == nil, let ch = out.floatChannelData else { return }
        let samples = Array(UnsafeBufferPointer(start: ch[0], count: Int(out.frameLength)))
        let n = AVAudioFramePosition(out.frameLength)
        q.async {
            guard self.running else { return }   // muted: drop audio captured around the pause
            self.analyzer?.analyze(out, atAudioFramePosition: self.analyzed)
            self.analyzed += n
            self.pending.append(contentsOf: samples)
            while self.pending.count >= FRAME {
                let f = Array(self.pending.prefix(FRAME))
                self.pending.removeFirst(FRAME)
                self.seg.feed(f)
            }
        }
    }
}

// Right Option tapped alone toggles a session. Holding it to type a character (Option-e) does not.
final class Hotkey {
    var downAt: TimeInterval = 0
    var clean = false

    func install() {
        NSEvent.addGlobalMonitorForEvents(matching: [.flagsChanged, .keyDown]) { [weak self] e in self?.handle(e) }
    }

    func handle(_ e: NSEvent) {
        if e.type == .keyDown { clean = false; return }
        if e.keyCode != 61 { clean = false; return }   // 61: right Option
        if e.modifierFlags.contains(.option) {
            downAt = e.timestamp
            clean = e.modifierFlags.intersection([.command, .control, .shift, .function]).isEmpty
        } else if clean && e.timestamp - downAt < 0.45 {
            clean = false
            emit(["key": "toggle"])
        }
    }
}

let mic = Mic()
let hotkey = Hotkey()

if let i = CommandLine.arguments.firstIndex(of: "--file"), i + 1 < CommandLine.arguments.count {
    mic.runFile(CommandLine.arguments[i + 1])
}

let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
hotkey.install()

Thread.detachNewThread {
    while let line = readLine() {
        let cmd = line.trimmingCharacters(in: .whitespaces)
        DispatchQueue.main.async {
            switch cmd {
            case "listen": mic.start()
            case "mute": mic.stop()
            case "quit": mic.stop(); exit(0)
            default: emit(["error": "unknown command \(cmd)"])
            }
        }
    }
    DispatchQueue.main.async { mic.stop(); exit(0) }  // the server went away
}

emit(["ready": true])
app.run()
