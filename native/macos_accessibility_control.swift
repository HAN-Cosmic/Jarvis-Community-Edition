import AppKit
import ApplicationServices
import Foundation

private struct HelperFailure: Error {
    let code: String
}

private let maxElements = 512
private let maxDepth = 10
private let signatureKeys = ["role", "subrole", "title", "description", "identifier"]

private func emit(ok: Bool, data: [String: Any]? = nil, error: String? = nil) {
    var payload: [String: Any] = ["ok": ok]
    if let data { payload["data"] = data }
    if let error { payload["error"] = error }
    guard JSONSerialization.isValidJSONObject(payload),
          let encoded = try? JSONSerialization.data(withJSONObject: payload),
          let text = String(data: encoded, encoding: .utf8) else {
        FileHandle.standardOutput.write(Data("{\"ok\":false,\"error\":\"serialization_failed\"}".utf8))
        return
    }
    FileHandle.standardOutput.write(Data(text.utf8))
}

private func cleanString(_ value: Any?, limit: Int = 500) -> String {
    let raw: String
    if let value = value as? String {
        raw = value
    } else if let value = value as? NSNumber {
        raw = value.stringValue
    } else {
        raw = ""
    }
    let scalars = raw.unicodeScalars.map { scalar -> Character in
        if scalar.value < 32 || scalar.value == 127 { return " " }
        return Character(String(scalar))
    }
    return String(scalars.prefix(limit)).trimmingCharacters(in: .whitespacesAndNewlines)
}

private func copyAttribute(_ element: AXUIElement, _ name: String) -> Any? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else {
        return nil
    }
    return value
}

private func stringAttribute(_ element: AXUIElement, _ name: String) -> String {
    cleanString(copyAttribute(element, name))
}

private func boolAttribute(_ element: AXUIElement, _ name: String, fallback: Bool) -> Bool {
    (copyAttribute(element, name) as? NSNumber)?.boolValue ?? fallback
}

private func actions(_ element: AXUIElement) -> [String] {
    var names: CFArray?
    var result: [String] = []
    if AXUIElementCopyActionNames(element, &names) == .success,
       let names = names as? [String] {
        result = names.filter { $0.range(of: "^AX[A-Za-z]+$", options: .regularExpression) != nil }
    }
    var settable = DarwinBoolean(false)
    if AXUIElementIsAttributeSettable(
        element,
        kAXValueAttribute as CFString,
        &settable
    ) == .success && settable.boolValue {
        result.append("AXSetValue")
    }
    var selectedTextSettable = DarwinBoolean(false)
    if AXUIElementIsAttributeSettable(
        element,
        kAXSelectedTextAttribute as CFString,
        &selectedTextSettable
    ) == .success && selectedTextSettable.boolValue {
        result.append("AXInsertText")
    }
    return Array(Set(result)).sorted()
}

private func axElements(_ value: Any?) -> [AXUIElement] {
    value as? [AXUIElement] ?? []
}

private func rootChildren(_ appElement: AXUIElement) -> [AXUIElement] {
    axElements(copyAttribute(appElement, kAXWindowsAttribute))
}

private func childElements(_ element: AXUIElement) -> [AXUIElement] {
    axElements(copyAttribute(element, kAXChildrenAttribute))
}

private func signature(_ element: AXUIElement) -> [String: String] {
    [
        "role": stringAttribute(element, kAXRoleAttribute),
        "subrole": stringAttribute(element, kAXSubroleAttribute),
        "title": stringAttribute(element, kAXTitleAttribute),
        "description": stringAttribute(element, kAXDescriptionAttribute),
        "identifier": stringAttribute(element, kAXIdentifierAttribute),
    ]
}

private func elementRecord(_ element: AXUIElement, path: [Int]) -> [String: Any]? {
    let identity = signature(element)
    guard let role = identity["role"],
          role.range(of: "^AX[A-Za-z]+$", options: .regularExpression) != nil else {
        return nil
    }
    return [
        "path": path,
        "role": role,
        "subrole": identity["subrole"] ?? "",
        "title": identity["title"] ?? "",
        "description": identity["description"] ?? "",
        "identifier": identity["identifier"] ?? "",
        "value": cleanString(copyAttribute(element, kAXValueAttribute)),
        "enabled": boolAttribute(element, kAXEnabledAttribute, fallback: true),
        "focused": boolAttribute(element, kAXFocusedAttribute, fallback: false),
        "actions": actions(element),
        "signature": identity,
    ]
}

private func snapshotElements(_ appElement: AXUIElement) -> (records: [[String: Any]], truncated: Bool) {
    var records: [[String: Any]] = []
    var truncated = false

    func visit(_ element: AXUIElement, path: [Int], depth: Int) {
        guard !truncated else { return }
        if records.count >= maxElements {
            truncated = true
            return
        }
        if let record = elementRecord(element, path: path) {
            records.append(record)
        }
        guard depth < maxDepth else { return }
        for (index, child) in childElements(element).enumerated() {
            visit(child, path: path + [index], depth: depth + 1)
            if truncated { return }
        }
    }

    for (index, window) in rootChildren(appElement).enumerated() {
        visit(window, path: [index], depth: 0)
        if truncated { break }
    }
    return (records, truncated)
}

private func exactRunningApplication(
    bundleID: String,
    expectedPID: pid_t? = nil,
    expectedLaunchTime: Double? = nil
) throws -> NSRunningApplication {
    let candidates = NSRunningApplication.runningApplications(withBundleIdentifier: bundleID)
        .filter { !$0.isTerminated }
    let matches: [NSRunningApplication]
    if let expectedPID {
        matches = candidates.filter { $0.processIdentifier == expectedPID }
    } else {
        matches = candidates
    }
    guard !matches.isEmpty else {
        throw HelperFailure(code: expectedPID == nil ? "app_not_running" : "stale_app")
    }
    guard matches.count == 1, let app = matches.first else {
        throw HelperFailure(code: "ambiguous_app_instance")
    }
    guard app.bundleIdentifier == bundleID,
          let launchTime = app.launchDate?.timeIntervalSince1970 else {
        throw HelperFailure(code: "stale_app")
    }
    if let expectedLaunchTime, abs(launchTime - expectedLaunchTime) > 0.001 {
        throw HelperFailure(code: "stale_app")
    }
    return app
}

private func requireAccessibility() throws {
    guard AXIsProcessTrusted() else {
        throw HelperFailure(code: "accessibility_denied")
    }
}

private func snapshot(bundleID: String) throws -> [String: Any] {
    try requireAccessibility()
    let app = try exactRunningApplication(bundleID: bundleID)
    guard let launchTime = app.launchDate?.timeIntervalSince1970 else {
        throw HelperFailure(code: "stale_app")
    }
    let appElement = AXUIElementCreateApplication(app.processIdentifier)
    let windows = rootChildren(appElement)
    let tree = snapshotElements(appElement)
    return [
        "trusted": true,
        "bundle_id": bundleID,
        "pid": Int(app.processIdentifier),
        "launch_time": launchTime,
        "app_name": cleanString(app.localizedName ?? bundleID, limit: 200),
        "frontmost": app.isActive,
        "window_count": windows.count,
        "truncated": tree.truncated,
        "elements": tree.records,
    ]
}

private func applicationState(bundleID: String) throws -> [String: Any] {
    let candidates = NSRunningApplication.runningApplications(withBundleIdentifier: bundleID)
        .filter { !$0.isTerminated }
    if candidates.isEmpty {
        return ["bundle_id": bundleID, "running": false]
    }
    guard candidates.count == 1, let app = candidates.first,
          let launchTime = app.launchDate?.timeIntervalSince1970 else {
        throw HelperFailure(code: "ambiguous_app_instance")
    }
    return [
        "bundle_id": bundleID,
        "running": true,
        "pid": Int(app.processIdentifier),
        "launch_time": launchTime,
        "app_name": cleanString(app.localizedName ?? bundleID, limit: 200),
        "frontmost": app.isActive,
    ]
}

private func waitForApplicationState(
    bundleID: String,
    running: Bool,
    expectedPID: pid_t? = nil,
    timeout: TimeInterval = 5
) throws -> [String: Any] {
    let deadline = Date().addingTimeInterval(timeout)
    repeat {
        let state = try applicationState(bundleID: bundleID)
        let isRunning = state["running"] as? Bool ?? false
        if isRunning == running {
            if !running { return state }
            if expectedPID == nil || (state["pid"] as? NSNumber)?.int32Value == expectedPID {
                return state
            }
        }
        Thread.sleep(forTimeInterval: 0.05)
    } while Date() < deadline
    throw HelperFailure(code: "postcondition_failed")
}

private func openApplication(bundleID: String, path: String) throws -> [String: Any] {
    let url = URL(fileURLWithPath: path).standardizedFileURL
    guard url.path.hasPrefix("/Applications/") || url.path.hasPrefix("/System/Applications/"),
          url.pathExtension == "app",
          FileManager.default.fileExists(atPath: url.path),
          Bundle(url: url)?.bundleIdentifier == bundleID else {
        throw HelperFailure(code: "invalid_application")
    }
    let configuration = NSWorkspace.OpenConfiguration()
    configuration.activates = true
    let semaphore = DispatchSemaphore(value: 0)
    var opened: NSRunningApplication?
    var openError: Error?
    NSWorkspace.shared.openApplication(at: url, configuration: configuration) { app, error in
        opened = app
        openError = error
        semaphore.signal()
    }
    guard semaphore.wait(timeout: .now() + 5) == .success,
          openError == nil,
          let app = opened,
          app.bundleIdentifier == bundleID else {
        throw HelperFailure(code: "open_failed")
    }
    _ = try waitForApplicationState(
        bundleID: bundleID,
        running: true,
        expectedPID: app.processIdentifier
    )
    guard app.activate(options: [.activateAllWindows]) else {
        throw HelperFailure(code: "activate_failed")
    }
    let deadline = Date().addingTimeInterval(2)
    repeat {
        let state = try applicationState(bundleID: bundleID)
        if state["frontmost"] as? Bool == true { return state }
        Thread.sleep(forTimeInterval: 0.05)
    } while Date() < deadline
    throw HelperFailure(code: "postcondition_failed")
}

private func activateApplication(_ request: [String: Any]) throws -> [String: Any] {
    guard let bundleID = request["bundle_id"] as? String,
          let rawPID = request["pid"] as? NSNumber,
          let rawLaunchTime = request["launch_time"] as? NSNumber else {
        throw HelperFailure(code: "invalid_request")
    }
    let app = try exactRunningApplication(
        bundleID: bundleID,
        expectedPID: pid_t(rawPID.int32Value),
        expectedLaunchTime: rawLaunchTime.doubleValue
    )
    guard app.activate(options: [.activateAllWindows]) else {
        throw HelperFailure(code: "activate_failed")
    }
    let deadline = Date().addingTimeInterval(2)
    repeat {
        let state = try applicationState(bundleID: bundleID)
        if state["frontmost"] as? Bool == true { return state }
        Thread.sleep(forTimeInterval: 0.05)
    } while Date() < deadline
    throw HelperFailure(code: "postcondition_failed")
}

private func quitApplication(_ request: [String: Any]) throws -> [String: Any] {
    guard let bundleID = request["bundle_id"] as? String,
          let rawPID = request["pid"] as? NSNumber,
          let rawLaunchTime = request["launch_time"] as? NSNumber else {
        throw HelperFailure(code: "invalid_request")
    }
    let pid = pid_t(rawPID.int32Value)
    let app = try exactRunningApplication(
        bundleID: bundleID,
        expectedPID: pid,
        expectedLaunchTime: rawLaunchTime.doubleValue
    )
    guard app.terminate() else {
        throw HelperFailure(code: "quit_failed")
    }
    return try waitForApplicationState(
        bundleID: bundleID,
        running: false,
        expectedPID: pid
    )
}

private func resolveElement(_ appElement: AXUIElement, path: [Int]) throws -> AXUIElement {
    guard !path.isEmpty, path.count <= 20 else {
        throw HelperFailure(code: "invalid_path")
    }
    let windows = rootChildren(appElement)
    guard path[0] >= 0, path[0] < windows.count else {
        throw HelperFailure(code: "stale_element")
    }
    var element = windows[path[0]]
    for index in path.dropFirst() {
        let children = childElements(element)
        guard index >= 0, index < children.count else {
            throw HelperFailure(code: "stale_element")
        }
        element = children[index]
    }
    return element
}

private func validateSignature(_ element: AXUIElement, expected: [String: Any]) throws {
    guard Set(expected.keys) == Set(signatureKeys) else {
        throw HelperFailure(code: "invalid_signature")
    }
    let current = signature(element)
    for key in signatureKeys {
        guard let expectedValue = expected[key] as? String,
              current[key] == expectedValue else {
            throw HelperFailure(code: "stale_element")
        }
    }
}

private func perform(_ request: [String: Any]) throws -> [String: Any] {
    try requireAccessibility()
    guard let bundleID = request["bundle_id"] as? String,
          let rawPID = request["pid"] as? NSNumber,
          let rawLaunchTime = request["launch_time"] as? NSNumber,
          let rawPath = request["path"] as? [NSNumber],
          let expectedSignature = request["signature"] as? [String: Any],
          let action = request["action"] as? String else {
        throw HelperFailure(code: "invalid_request")
    }
    let pid = pid_t(rawPID.int32Value)
    let launchTime = rawLaunchTime.doubleValue
    let path = rawPath.map { $0.intValue }
    let app = try exactRunningApplication(
        bundleID: bundleID,
        expectedPID: pid,
        expectedLaunchTime: launchTime
    )
    let appElement = AXUIElementCreateApplication(app.processIdentifier)
    let element = try resolveElement(appElement, path: path)
    try validateSignature(element, expected: expectedSignature)

    if action == "press" {
        guard AXUIElementPerformAction(element, kAXPressAction as CFString) == .success else {
            throw HelperFailure(code: "action_failed")
        }
        return ["performed": true]
    }
    if action == "set_value" {
        guard let value = request["value"] as? String, !value.isEmpty, value.count <= 500 else {
            throw HelperFailure(code: "invalid_value")
        }
        let role = stringAttribute(element, kAXRoleAttribute)
        guard ["AXTextArea", "AXTextField", "AXComboBox"].contains(role) else {
            throw HelperFailure(code: "not_editable")
        }
        var settable = DarwinBoolean(false)
        guard AXUIElementIsAttributeSettable(
            element,
            kAXValueAttribute as CFString,
            &settable
        ) == .success && settable.boolValue else {
            throw HelperFailure(code: "not_editable")
        }
        guard AXUIElementSetAttributeValue(
            element,
            kAXValueAttribute as CFString,
            value as CFString
        ) == .success else {
            throw HelperFailure(code: "action_failed")
        }
        let observedValue = cleanString(copyAttribute(element, kAXValueAttribute))
        return ["performed": true, "value": observedValue]
    }
    if action == "insert_text" {
        guard let value = request["value"] as? String, !value.isEmpty, value.count <= 500 else {
            throw HelperFailure(code: "invalid_value")
        }
        let role = stringAttribute(element, kAXRoleAttribute)
        guard ["AXTextArea", "AXTextField", "AXComboBox"].contains(role),
              let before = copyAttribute(element, kAXValueAttribute) as? String,
              before.utf16.count <= 1_000_000,
              let rawRangeValue = copyAttribute(element, kAXSelectedTextRangeAttribute),
              CFGetTypeID(rawRangeValue as CFTypeRef) == AXValueGetTypeID() else {
            throw HelperFailure(code: "not_editable")
        }
        let rangeValue = rawRangeValue as! AXValue
        guard AXValueGetType(rangeValue) == .cfRange else {
            throw HelperFailure(code: "not_editable")
        }
        var selectedRange = CFRange()
        guard AXValueGetValue(rangeValue, .cfRange, &selectedRange),
              selectedRange.location >= 0,
              selectedRange.length >= 0,
              selectedRange.location + selectedRange.length <= before.utf16.count else {
            throw HelperFailure(code: "not_editable")
        }
        var selectedTextSettable = DarwinBoolean(false)
        guard AXUIElementIsAttributeSettable(
            element,
            kAXSelectedTextAttribute as CFString,
            &selectedTextSettable
        ) == .success && selectedTextSettable.boolValue else {
            throw HelperFailure(code: "not_editable")
        }
        let expected = NSMutableString(string: before)
        expected.replaceCharacters(
            in: NSRange(location: selectedRange.location, length: selectedRange.length),
            with: value
        )
        guard AXUIElementSetAttributeValue(
            element,
            kAXSelectedTextAttribute as CFString,
            value as CFString
        ) == .success,
              let observed = copyAttribute(element, kAXValueAttribute) as? String else {
            throw HelperFailure(code: "action_failed")
        }
        return [
            "performed": true,
            "verified": observed == expected as String,
            "document_length": observed.count,
        ]
    }
    throw HelperFailure(code: "unsupported_action")
}

private func run() throws -> [String: Any] {
    let input = FileHandle.standardInput.readDataToEndOfFile()
    guard !input.isEmpty, input.count <= 64 * 1024,
          let raw = try JSONSerialization.jsonObject(with: input) as? [String: Any],
          let operation = raw["operation"] as? String else {
        throw HelperFailure(code: "invalid_request")
    }
    if operation == "snapshot" {
        guard Set(raw.keys) == Set(["operation", "bundle_id"]),
              let bundleID = raw["bundle_id"] as? String else {
            throw HelperFailure(code: "invalid_request")
        }
        return try snapshot(bundleID: bundleID)
    }
    if operation == "app_state" {
        guard Set(raw.keys) == Set(["operation", "bundle_id"]),
              let bundleID = raw["bundle_id"] as? String else {
            throw HelperFailure(code: "invalid_request")
        }
        return try applicationState(bundleID: bundleID)
    }
    if operation == "open_app" {
        guard Set(raw.keys) == Set(["operation", "bundle_id", "path"]),
              let bundleID = raw["bundle_id"] as? String,
              let path = raw["path"] as? String else {
            throw HelperFailure(code: "invalid_request")
        }
        return try openApplication(bundleID: bundleID, path: path)
    }
    if operation == "activate_app" || operation == "quit_app" {
        guard Set(raw.keys) == Set(["operation", "bundle_id", "pid", "launch_time"]) else {
            throw HelperFailure(code: "invalid_request")
        }
        return try operation == "activate_app"
            ? activateApplication(raw)
            : quitApplication(raw)
    }
    if operation == "perform" {
        let allowed = Set([
            "operation", "bundle_id", "pid", "launch_time", "path",
            "signature", "action", "value",
        ])
        guard Set(raw.keys).isSubset(of: allowed) else {
            throw HelperFailure(code: "invalid_request")
        }
        return try perform(raw)
    }
    throw HelperFailure(code: "unsupported_operation")
}

do {
    emit(ok: true, data: try run())
} catch let failure as HelperFailure {
    emit(ok: false, error: failure.code)
} catch {
    emit(ok: false, error: "helper_failed")
}
