import AppKit
import ApplicationServices
import CoreGraphics
import Foundation
import Vision

// The current SDK marks this API unavailable, but macOS still exports it for
// compatibility.  Declaring the existing symbol directly keeps the helper
// synchronous and lets us OCR one already-authorized on-screen app window.
@_silgen_name("CGWindowListCreateImage")
private func legacyCGWindowListCreateImage(
    _ screenBounds: CGRect,
    _ listOption: CGWindowListOption,
    _ windowID: CGWindowID,
    _ imageOption: CGWindowImageOption
) -> Unmanaged<CGImage>?

private let bundleIdentifier = "com.netease.163music"

private struct AppWindow {
    let id: CGWindowID
    let bounds: CGRect
}

private enum ControlError: Error, CustomStringConvertible {
    case accessibilityRequired
    case appUnavailable
    case windowUnavailable
    case captureUnavailable
    case invalidArguments
    case searchNotVerified
    case playbackNotVerified

    var description: String {
        switch self {
        case .accessibilityRequired: return "accessibility_required"
        case .appUnavailable: return "app_unavailable"
        case .windowUnavailable: return "window_unavailable"
        case .captureUnavailable: return "screen_capture_unavailable"
        case .invalidArguments: return "invalid_arguments"
        case .searchNotVerified: return "search_not_verified"
        case .playbackNotVerified: return "playback_not_verified"
        }
    }
}

private func jsonLine(_ value: [String: Any]) {
    guard JSONSerialization.isValidJSONObject(value),
          let data = try? JSONSerialization.data(withJSONObject: value),
          let line = String(data: data, encoding: .utf8) else { return }
    print(line)
}

private func runningApplication() -> NSRunningApplication? {
    NSRunningApplication.runningApplications(withBundleIdentifier: bundleIdentifier).first
}

private func waitForApplication() -> NSRunningApplication? {
    let configuration = NSWorkspace.OpenConfiguration()
    configuration.activates = true
    NSWorkspace.shared.openApplication(
        at: URL(fileURLWithPath: "/Applications/网易云音乐.app"),
        configuration: configuration,
        completionHandler: nil
    )
    let deadline = Date().addingTimeInterval(5)
    repeat {
        if let app = runningApplication() { return app }
        Thread.sleep(forTimeInterval: 0.1)
    } while Date() < deadline
    return nil
}

private func appWindow(pid: pid_t) -> AppWindow? {
    guard let raw = CGWindowListCopyWindowInfo(
        [.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID
    ) as? [[String: Any]] else { return nil }

    let candidates = raw.compactMap { info -> AppWindow? in
        guard (info[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value == pid,
              (info[kCGWindowLayer as String] as? NSNumber)?.intValue == 0,
              let number = (info[kCGWindowNumber as String] as? NSNumber)?.uint32Value,
              let boundsMap = info[kCGWindowBounds as String] as? [String: Any],
              let bounds = CGRect(dictionaryRepresentation: boundsMap as CFDictionary),
              bounds.width >= 800, bounds.height >= 550,
              bounds.width <= 1800, bounds.height <= 1200
        else { return nil }
        return AppWindow(id: number, bounds: bounds)
    }
    // NetEase exposes an additional oversized CEF surface.  The smallest
    // normal-sized layer-zero window is the visible player window.
    return candidates.min { lhs, rhs in
        lhs.bounds.width * lhs.bounds.height < rhs.bounds.width * rhs.bounds.height
    }
}

private func windowDiagnostics() -> [[String: Any]] {
    guard let raw = CGWindowListCopyWindowInfo(
        [.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID
    ) as? [[String: Any]] else { return [] }
    return raw.compactMap { info in
        let owner = info[kCGWindowOwnerName as String] as? String ?? ""
        let layer = (info[kCGWindowLayer as String] as? NSNumber)?.intValue ?? -1
        guard layer == 0 else { return nil }
        return [
            "owner": owner,
            "pid": (info[kCGWindowOwnerPID as String] as? NSNumber)?.intValue ?? -1,
            "layer": layer,
            "number": (info[kCGWindowNumber as String] as? NSNumber)?.intValue ?? -1,
            "bounds": String(describing: info[kCGWindowBounds as String] ?? ""),
        ]
    }
}

private func postKey(_ keyCode: CGKeyCode, flags: CGEventFlags = []) {
    guard let source = CGEventSource(stateID: .hidSystemState),
          let down = CGEvent(keyboardEventSource: source, virtualKey: keyCode, keyDown: true),
          let up = CGEvent(keyboardEventSource: source, virtualKey: keyCode, keyDown: false)
    else { return }
    down.flags = flags
    up.flags = flags
    down.post(tap: .cghidEventTap)
    up.post(tap: .cghidEventTap)
}

private func postText(_ text: String) {
    guard let source = CGEventSource(stateID: .hidSystemState) else { return }
    let utf16 = Array(text.utf16)
    var offset = 0
    while offset < utf16.count {
        let end = min(offset + 20, utf16.count)
        let chunk = Array(utf16[offset..<end])
        guard let down = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: true),
              let up = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: false)
        else { return }
        chunk.withUnsafeBufferPointer { buffer in
            down.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: buffer.baseAddress!)
            up.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: buffer.baseAddress!)
        }
        down.post(tap: .cghidEventTap)
        up.post(tap: .cghidEventTap)
        offset = end
    }
}

private func click(_ point: CGPoint, count: Int = 1) {
    guard let source = CGEventSource(stateID: .hidSystemState),
          let move = CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: point, mouseButton: .left),
          let down = CGEvent(mouseEventSource: source, mouseType: .leftMouseDown, mouseCursorPosition: point, mouseButton: .left),
          let up = CGEvent(mouseEventSource: source, mouseType: .leftMouseUp, mouseCursorPosition: point, mouseButton: .left)
    else { return }
    _ = CGWarpMouseCursorPosition(point)
    Thread.sleep(forTimeInterval: 0.05)
    move.post(tap: .cghidEventTap)
    for clickIndex in 1...max(1, min(count, 2)) {
        down.setIntegerValueField(.mouseEventClickState, value: Int64(clickIndex))
        up.setIntegerValueField(.mouseEventClickState, value: Int64(clickIndex))
        down.post(tap: .cghidEventTap)
        up.post(tap: .cghidEventTap)
        if count > 1 { Thread.sleep(forTimeInterval: 0.06) }
    }
}

private func relativePoint(_ bounds: CGRect, x: CGFloat, y: CGFloat) -> CGPoint {
    CGPoint(x: bounds.minX + bounds.width * x, y: bounds.minY + bounds.height * y)
}

private func capture(_ window: AppWindow) throws -> CGImage {
    guard let unmanaged = legacyCGWindowListCreateImage(
        .null, .optionIncludingWindow, window.id, [.boundsIgnoreFraming, .bestResolution]
    ) else { throw ControlError.captureUnavailable }
    return unmanaged.takeRetainedValue()
}

private struct TextObservation {
    let text: String
    let box: CGRect
}

private func recognizedObservations(_ image: CGImage) -> [TextObservation] {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = true
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    let handler = VNImageRequestHandler(cgImage: image, options: [:])
    try? handler.perform([request])
    return (request.results ?? []).compactMap { observation in
        guard let text = observation.topCandidates(1).first?.string else { return nil }
        return TextObservation(text: text, box: observation.boundingBox)
    }
}

private func recognizedText(_ image: CGImage) -> [String] {
    recognizedObservations(image).map(\.text)
}

private func bottomPlayerText(_ image: CGImage) -> [String] {
    let height = CGFloat(image.height)
    let crop = CGRect(
        x: 0,
        y: height * 0.82,
        width: CGFloat(image.width),
        height: height * 0.18
    )
    guard let player = image.cropping(to: crop) else { return [] }
    return recognizedText(player)
}

private func containsAll(_ text: String, tokens: [String]) -> Bool {
    let normalized = text.replacingOccurrences(of: " ", with: "").lowercased()
    return tokens.allSatisfy { normalized.contains($0.replacingOccurrences(of: " ", with: "").lowercased()) }
}

private func waitForText(window: AppWindow, tokens: [String], timeout: TimeInterval) -> (Bool, [String]) {
    let deadline = Date().addingTimeInterval(timeout)
    var latest: [String] = []
    repeat {
        if let image = try? capture(window) {
            latest = recognizedText(image)
            if containsAll(latest.joined(separator: "\n"), tokens: tokens) {
                return (true, latest)
            }
        }
        Thread.sleep(forTimeInterval: 0.25)
    } while Date() < deadline
    return (false, latest)
}

private func waitForPlayerText(window: AppWindow, tokens: [String], timeout: TimeInterval) -> (Bool, [String]) {
    let deadline = Date().addingTimeInterval(timeout)
    var latest: [String] = []
    repeat {
        if let image = try? capture(window) {
            latest = bottomPlayerText(image)
            if containsAll(latest.joined(separator: "\n"), tokens: tokens) {
                return (true, latest)
            }
        }
        Thread.sleep(forTimeInterval: 0.25)
    } while Date() < deadline
    return (false, latest)
}

private func findSongObservation(
    window: AppWindow,
    artist: String,
    song: String,
    timeout: TimeInterval
) -> TextObservation? {
    let deadline = Date().addingTimeInterval(timeout)
    repeat {
        if let image = try? capture(window) {
            let observations = recognizedObservations(image)
            let allText = observations.map(\.text).joined(separator: "\n")
            if containsAll(allText, tokens: [artist, song]) {
                let normalizedSong = song.replacingOccurrences(of: " ", with: "").lowercased()
                let candidates = observations.filter { observation in
                    let normalized = observation.text.replacingOccurrences(of: " ", with: "").lowercased()
                    return normalized.contains(normalizedSong)
                        && observation.box.midY > 0.18
                        && observation.box.midY < 0.75
                        && observation.box.width < 0.55
                }
                if let best = candidates.max(by: { $0.box.midY < $1.box.midY }) {
                    return best
                }
            }
        }
        Thread.sleep(forTimeInterval: 0.25)
    } while Date() < deadline
    return nil
}

private func screenPoint(window: AppWindow, observation: TextObservation) -> CGPoint {
    CGPoint(
        x: window.bounds.minX + observation.box.midX * window.bounds.width,
        y: window.bounds.minY + (1 - observation.box.midY) * window.bounds.height
    )
}

private func songCardPlayPoint(window: AppWindow, observation: TextObservation) -> CGPoint {
    let titlePoint = screenPoint(window: window, observation: observation)
    return CGPoint(
        x: max(window.bounds.minX + 8, titlePoint.x - window.bounds.width * 0.07),
        y: titlePoint.y
    )
}

private typealias PasteboardSnapshot = [[NSPasteboard.PasteboardType: Data]]

private func snapshotPasteboard() -> PasteboardSnapshot {
    NSPasteboard.general.pasteboardItems?.map { item in
        Dictionary(uniqueKeysWithValues: item.types.compactMap { type in
            item.data(forType: type).map { (type, $0) }
        })
    } ?? []
}

private func restorePasteboard(_ snapshot: PasteboardSnapshot) {
    let pasteboard = NSPasteboard.general
    pasteboard.clearContents()
    let items = snapshot.map { values -> NSPasteboardItem in
        let item = NSPasteboardItem()
        for (type, data) in values { item.setData(data, forType: type) }
        return item
    }
    if !items.isEmpty { pasteboard.writeObjects(items) }
}

private func pasteText(_ text: String) {
    let pasteboard = NSPasteboard.general
    pasteboard.clearContents()
    pasteboard.setString(text, forType: .string)
    postKey(9, flags: .maskCommand) // Command-V
}

private func copyAttribute(_ element: AXUIElement, _ attribute: String) -> AnyObject? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, attribute as CFString, &value) == .success else {
        return nil
    }
    return value
}

private func axChildren(_ element: AXUIElement) -> [AXUIElement] {
    copyAttribute(element, kAXChildrenAttribute) as? [AXUIElement] ?? []
}

private func axTitle(_ element: AXUIElement) -> String {
    copyAttribute(element, kAXTitleAttribute) as? String ?? ""
}

private func playbackMenuItem(pid: pid_t) -> AXUIElement? {
    let app = AXUIElementCreateApplication(pid)
    guard let rawMenuBar = copyAttribute(app, kAXMenuBarAttribute) else { return nil }
    let menuBar = rawMenuBar as! AXUIElement
    guard let control = axChildren(menuBar).first(where: { axTitle($0) == "控制" }) else { return nil }
    _ = AXUIElementPerformAction(control, kAXPressAction as CFString)
    Thread.sleep(forTimeInterval: 0.08)
    guard let menu = axChildren(control).first else { return nil }
    return axChildren(menu).first(where: { ["播放", "暂停"].contains(axTitle($0)) })
}

private func ensurePlaying(pid: pid_t) -> Bool {
    guard let item = playbackMenuItem(pid: pid) else { return false }
    if axTitle(item) == "播放" {
        guard AXUIElementPerformAction(item, kAXPressAction as CFString) == .success else {
            return false
        }
    } else { postKey(53) } // Escape closes the inspected menu.
    let deadline = Date().addingTimeInterval(2)
    repeat {
        if let current = playbackMenuItem(pid: pid), axTitle(current) == "暂停" {
            postKey(53)
            return true
        }
        Thread.sleep(forTimeInterval: 0.1)
    } while Date() < deadline
    return false
}

private func searchAndPlay(artist: String, song: String, play: Bool) throws -> [String: Any] {
    guard !artist.isEmpty, !song.isEmpty,
          artist.count <= 80, song.count <= 120,
          !artist.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }),
          !song.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) })
    else { throw ControlError.invalidArguments }
    guard AXIsProcessTrusted(), CGPreflightPostEventAccess() else {
        throw ControlError.accessibilityRequired
    }
    guard let app = waitForApplication() else { throw ControlError.appUnavailable }
    app.activate(options: [.activateAllWindows])
    Thread.sleep(forTimeInterval: 0.4)
    guard let window = appWindow(pid: app.processIdentifier) else {
        throw ControlError.windowUnavailable
    }

    let pasteboard = snapshotPasteboard()
    defer { restorePasteboard(pasteboard) }
    let searchPoint = relativePoint(window.bounds, x: 0.38, y: 0.066)
    click(searchPoint)
    FileHandle.standardError.write(Data("searchPoint=\(searchPoint) cursor=\(CGEvent(source: nil)?.location ?? .zero)\n".utf8))
    Thread.sleep(forTimeInterval: 0.1)
    postKey(0, flags: .maskCommand) // Command-A
    pasteText("\(artist) \(song)")
    Thread.sleep(forTimeInterval: 0.7)
    postKey(36) // Return

    let search = waitForText(window: window, tokens: [artist, song], timeout: 6)
    guard search.0 else { throw ControlError.searchNotVerified }
    if !play {
        return [
            "ok": true,
            "verified": true,
            "artist": artist,
            "song": song,
            "window_id": Int(window.id),
            "evidence": "window_ocr",
        ]
    }

    guard let result = findSongObservation(
        window: window, artist: artist, song: song, timeout: 2
    ) else { throw ControlError.searchNotVerified }
    let playPoint = songCardPlayPoint(window: window, observation: result)
    click(playPoint, count: 2)
    FileHandle.standardError.write(Data("match=\(result.text) box=\(result.box) playPoint=\(playPoint) cursor=\(CGEvent(source: nil)?.location ?? .zero)\n".utf8))
    Thread.sleep(forTimeInterval: 1.0)

    guard ensurePlaying(pid: app.processIdentifier) else {
        throw ControlError.playbackNotVerified
    }

    let playback = waitForPlayerText(window: window, tokens: [artist, song], timeout: 4)
    guard playback.0 else { throw ControlError.playbackNotVerified }
    return [
        "ok": true,
        "verified": true,
        "artist": artist,
        "song": song,
        "window_id": Int(window.id),
        "evidence": "window_ocr",
    ]
}

var artist: String?
var song: String?
let searchOnly = CommandLine.arguments.contains("--search-only")
if CommandLine.arguments.contains("--diagnose") {
    let mouse = CGEvent(source: nil)?.location ?? .zero
    jsonLine([
        "windows": windowDiagnostics(),
        "mouse": ["x": mouse.x, "y": mouse.y],
    ])
    exit(0)
}
var index = 1
let arguments = CommandLine.arguments
while index < arguments.count {
    switch arguments[index] {
    case "--artist" where index + 1 < arguments.count:
        artist = arguments[index + 1]
        index += 2
    case "--song" where index + 1 < arguments.count:
        song = arguments[index + 1]
        index += 2
    default:
        index = arguments.count
    }
}

if CommandLine.arguments.contains("--inspect"),
   let inspectArtist = artist,
   let inspectSong = song,
   let app = runningApplication(),
   let window = appWindow(pid: app.processIdentifier),
   let image = try? capture(window) {
    let rows = recognizedObservations(image).map { observation in
        [
            "text": observation.text,
            "x": observation.box.midX,
            "y": observation.box.midY,
            "width": observation.box.width,
            "height": observation.box.height,
        ] as [String: Any]
    }
    let match = findSongObservation(
        window: window, artist: inspectArtist, song: inspectSong, timeout: 0.1
    )
    let point = match.map { screenPoint(window: window, observation: $0) }
    jsonLine([
        "rows": rows,
        "match": match?.text ?? "",
        "point": ["x": point?.x ?? -1, "y": point?.y ?? -1],
        "window": String(describing: window.bounds),
    ])
    exit(0)
}

do {
    guard let artist, let song else { throw ControlError.invalidArguments }
    jsonLine(try searchAndPlay(artist: artist, song: song, play: !searchOnly))
    exit(0)
} catch {
    jsonLine(["ok": false, "verified": false, "error": String(describing: error)])
    exit(1)
}
