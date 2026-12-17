import AVFoundation
import Cocoa
import FlutterMacOS

class MainFlutterWindow: NSWindow {
  let flutter = FlutterViewController()

  override func awakeFromNib() {
    styleMask.insert(.fullSizeContentView)
    titleVisibility = .hidden
    titlebarAppearsTransparent = true
    appearance = NSAppearance(named: .darkAqua)
    isReleasedWhenClosed = false
    flutter.backgroundColor = NSColor(calibratedRed: 0.0, green: 0.015, blue: 0.015, alpha: 1)
    contentViewController = flutter
    contentMinSize = NSSize(width: 530, height: 470)
    let visible = NSScreen.main?.visibleFrame.size ?? NSSize(width: 820, height: 800)
    setContentSize(NSSize(width: min(820, visible.width), height: min(800, visible.height)))
    center()
    // Install alongside the plugins, before Dart can check microphone access.
    let permissions = FlutterMethodChannel(
      name: "com.assistant/permission", binaryMessenger: flutter.engine.binaryMessenger
    )
    permissions.setMethodCallHandler { call, result in
      switch call.method {
      case "requestMicrophonePermission": MainFlutterWindow.requestMicrophonePermission(result: result)
      case "checkMicrophonePermission": MainFlutterWindow.checkMicrophonePermission(result: result)
      default: result(FlutterMethodNotImplemented)
      }
    }
    let registrar = flutter.registrar(forPlugin: "JarvisParticles")
    registrar.register(ParticleFactory(flutter.engine.binaryMessenger), withId: "jarvis/particles")
    RegisterGeneratedPlugins(registry: flutter)
    super.awakeFromNib()
  }

  private static func requestMicrophonePermission(result: @escaping FlutterResult) {
    AVCaptureDevice.requestAccess(for: .audio) { granted in
      DispatchQueue.main.async {
        result(granted)
      }
    }
  }

  private static func checkMicrophonePermission(result: @escaping FlutterResult) {
    let status = AVCaptureDevice.authorizationStatus(for: .audio)
    switch status {
    case .authorized:
      result("granted")
    case .denied:
      result("denied")
    case .notDetermined:
      result("undetermined")
    case .restricted:
      result("denied")
    @unknown default:
      result("unknown")
    }
  }
}

private final class ParticleFactory: NSObject, FlutterPlatformViewFactory {
  let messenger: FlutterBinaryMessenger

  init(_ messenger: FlutterBinaryMessenger) { self.messenger = messenger }

  func create(withViewIdentifier id: Int64, arguments args: Any?) -> NSView {
    ParticleView(id: id, messenger: messenger)
  }
}

// Only the moving highlights are native. The detailed sphere stays in Flutter.
private final class ParticleView: NSView {
  private let channel: FlutterMethodChannel
  private let orbit = CALayer()
  private let dust = CAShapeLayer()
  private let arcs = CAShapeLayer()
  private let halo = CAShapeLayer()
  private var period = 0

  override func hitTest(_ point: NSPoint) -> NSView? { nil }

  init(id: Int64, messenger: FlutterBinaryMessenger) {
    channel = FlutterMethodChannel(name: "jarvis/particles/\(id)", binaryMessenger: messenger)
    super.init(frame: .zero)
    wantsLayer = true
    orbit.bounds = CGRect(x: -300, y: -300, width: 600, height: 600)
    orbit.speed = 0
    layer?.addSublayer(orbit)
    let tint = NSColor(srgbRed: 0.41, green: 0.96, blue: 0.93, alpha: 1).cgColor
    let dots = CGMutablePath()
    for i in 0..<600 {
      let a = CGFloat(i) * 2.39996
      let band = 0.5 + 0.5 * sin(CGFloat(i) * 12.9)
      let r = 273 - 33 * band + 4 * sin(7 * a) + 4 * cos(4 * a)
      dots.addEllipse(in: CGRect(x: r * cos(a) - 0.8, y: r * sin(a) - 0.8, width: 1.6, height: 1.6))
    }
    dust.path = dots
    dust.fillColor = NSColor(srgbRed: 0.68, green: 1, blue: 0.97, alpha: 1).cgColor
    let segments = CGMutablePath()
    for i in 0..<3 {
      let a = CGFloat(i) * 2 * .pi / 3
      segments.move(to: CGPoint(x: 92 * cos(a), y: 92 * sin(a)))
      segments.addArc(center: .zero, radius: 92, startAngle: a, endAngle: a + 0.68, clockwise: false)
    }
    arcs.path = segments
    halo.path = CGPath(ellipseIn: CGRect(x: -87, y: -87, width: 174, height: 174), transform: nil)
    for shape in [arcs, halo] {
      shape.fillColor = nil
      shape.strokeColor = tint
      shape.lineWidth = 1.5
    }
    halo.shadowPath = halo.path?.copy(strokingWithWidth: 7, lineCap: .round, lineJoin: .round, miterLimit: 1)
    halo.shadowColor = tint
    halo.shadowOpacity = 1
    halo.shadowRadius = 8
    halo.shadowOffset = .zero
    for shape in [dust, arcs, halo] {
      shape.bounds = orbit.bounds
      shape.contentsScale = NSScreen.main?.backingScaleFactor ?? 2
      orbit.addSublayer(shape)
    }
    channel.setMethodCallHandler { [weak self] call, result in
      guard call.method == "update", let args = call.arguments as? [String: Any],
            let seconds = args["period"] as? Int, let level = args["level"] as? Double else {
        result(FlutterMethodNotImplemented)
        return
      }
      self?.update(seconds, level: level)
      result(nil)
    }
  }

  required init?(coder: NSCoder) { fatalError("Use init(id:messenger:)") }

  override func layout() {
    super.layout()
    CATransaction.begin()
    CATransaction.setDisableActions(true)
    orbit.position = CGPoint(x: bounds.midX, y: bounds.midY)
    let scale = min(bounds.width, bounds.height) / 600
    orbit.setAffineTransform(CGAffineTransform(scaleX: scale, y: scale))
    CATransaction.commit()
  }

  // AppKit may discard animations added before the view joins its window.
  private func ensureRotation() {
    guard window != nil && orbit.speed > 0 else { return }
    for shape in [dust, arcs] where shape.animation(forKey: "orbit") == nil {
      let rotation = CABasicAnimation(keyPath: "transform.rotation.z")
      rotation.fromValue = 0
      rotation.toValue = (shape === dust ? -2 : 2) * Double.pi
      rotation.duration = 32
      rotation.repeatCount = .greatestFiniteMagnitude
      rotation.beginTime = 0.000001
      rotation.isRemovedOnCompletion = false
      shape.add(rotation, forKey: "orbit")
    }
  }

  override func viewDidMoveToWindow() {
    super.viewDidMoveToWindow()
    NotificationCenter.default.removeObserver(self, name: NSWindow.didChangeOcclusionStateNotification, object: nil)
    if let window {
      NotificationCenter.default.addObserver(self, selector: #selector(syncSpeed),
        name: NSWindow.didChangeOcclusionStateNotification, object: window)
    }
    syncSpeed()
  }

  private func update(_ seconds: Int, level: Double) {
    period = seconds
    syncSpeed()
    CATransaction.begin()
    CATransaction.setAnimationDuration(0.12)
    dust.setAffineTransform(CGAffineTransform(scaleX: 1 + level * 0.04, y: 1 + level * 0.04))
    arcs.opacity = Float(0.65 + level * 0.3)
    halo.opacity = Float(0.36 + level * 0.4)
    halo.setAffineTransform(CGAffineTransform(scaleX: 1 + level * 0.16, y: 1 + level * 0.16))
    CATransaction.commit()
  }

  @objc private func syncSpeed() {
    let visible = window?.occlusionState.contains(.visible) == true
    let speed: Float = visible && period > 0 ? 32 / Float(period) : 0
    if speed > 0 {
      DispatchQueue.main.async { [weak self] in self?.ensureRotation() }
    }
    guard speed != orbit.speed else { return }
    // Preserve local time across pauses and changes of conversation state.
    let now = CACurrentMediaTime()
    let local = orbit.convertTime(now, from: nil)
    orbit.beginTime = orbit.superlayer?.convertTime(now, from: nil) ?? now
    orbit.timeOffset = local
    orbit.speed = speed
  }

  deinit { channel.setMethodCallHandler(nil) }
}
