import AVFoundation
import Foundation

let engine = AVAudioEngine()
let input = engine.inputNode
let outputQueue = DispatchQueue(label: "jarvis.voice.capture.stdout")

do {
    try input.setVoiceProcessingEnabled(true)
} catch {
    FileHandle.standardError.write(Data("VOICE_PROCESSING_ERROR \(error)\n".utf8))
    exit(2)
}

guard input.isVoiceProcessingEnabled else {
    FileHandle.standardError.write(Data("VOICE_PROCESSING_DISABLED\n".utf8))
    exit(3)
}

let format = input.outputFormat(forBus: 0)
guard format.sampleRate > 0, format.channelCount > 0 else {
    FileHandle.standardError.write(Data("INVALID_INPUT_FORMAT\n".utf8))
    exit(4)
}

input.installTap(onBus: 0, bufferSize: 480, format: format) { buffer, _ in
    guard let channels = buffer.floatChannelData, buffer.frameLength > 0 else { return }
    let frames = Int(buffer.frameLength)
    let bytes = Data(bytes: channels[0], count: frames * MemoryLayout<Float>.size)
    outputQueue.async {
        do {
            try FileHandle.standardOutput.write(contentsOf: bytes)
        } catch {
            exit(0)
        }
    }
}

do {
    engine.prepare()
    try engine.start()
    FileHandle.standardError.write(
        Data("READY sample_rate=\(Int(format.sampleRate)) channels=1 voice_processing=1\n".utf8)
    )
} catch {
    FileHandle.standardError.write(Data("ENGINE_START_ERROR \(error)\n".utf8))
    exit(5)
}

RunLoop.current.run()
