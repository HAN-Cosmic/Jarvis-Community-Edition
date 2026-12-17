import Cocoa
import FlutterMacOS

@main
class AppDelegate: FlutterAppDelegate {
  override func applicationDidFinishLaunching(_ aNotification: Notification) {
    // FlutterAppDelegate does not implement this optional delegate callback.
    NSApp.setActivationPolicy(.accessory)
    NotificationCenter.default.addObserver(
      self, selector: #selector(stopBundledOverlay),
      name: NSApplication.willTerminateNotification, object: NSApp
    )
  }

  @objc private func stopBundledOverlay(_ notification: Notification) {
    let overlay = Bundle.main.bundleURL
      .appendingPathComponent("Contents/Helpers/assistant_overlay.app")
      .standardizedFileURL.path
    for app in NSWorkspace.shared.runningApplications
      where app.bundleURL?.standardizedFileURL.path == overlay {
      app.terminate()
    }
  }

  override func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
    mainFlutterWindow?.deminiaturize(nil)
    mainFlutterWindow?.makeKeyAndOrderFront(nil)
    sender.activate(ignoringOtherApps: true)
    return true
  }

  override func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
    return false
  }

  override func applicationSupportsSecureRestorableState(_ app: NSApplication) -> Bool {
    return true
  }
}