import ARKit
import Flutter
import UIKit

/// Method channel `sdt_ar_capture`, event channel `sdt_ar_capture/telemetry`, platform view `sdt_ar_capture/preview`.
public class SdtArCapturePlugin: NSObject, FlutterPlugin, FlutterStreamHandler {
  private let recorder = ARRecorder()
  private var factory: ARPreviewFactory?
  private var sink: FlutterEventSink?

  public static func register(with registrar: FlutterPluginRegistrar) {
    let instance = SdtArCapturePlugin()
    let factory = ARPreviewFactory(recorder: instance.recorder)
    instance.factory = factory
    let channel = FlutterMethodChannel(name: "sdt_ar_capture", binaryMessenger: registrar.messenger())
    registrar.addMethodCallDelegate(instance, channel: channel)
    let events = FlutterEventChannel(name: "sdt_ar_capture/telemetry", binaryMessenger: registrar.messenger())
    events.setStreamHandler(instance)
    registrar.register(factory, withId: "sdt_ar_capture/preview")
    instance.recorder.onMessage = { [weak instance] message in instance?.sink?(message) }
  }

  private static func error(_ e: RecorderError) -> FlutterError {
    FlutterError(code: e.code, message: e.message, details: nil)
  }

  public func handle(_ call: FlutterMethodCall, result: @escaping FlutterResult) {
    let args = call.arguments as? [String: Any] ?? [:]
    switch call.method {
    case "capabilities":
      result(ARRecorder.capabilities())
    case "ensureInstalled":
      result(ARWorldTrackingConfiguration.isSupported ? "ready" : "unsupported")
    case "startSession":
      do {
        try recorder.startSession(depth: args["depth"] as? Bool ?? true)
        result(nil)
      } catch let e as RecorderError {
        result(Self.error(e))
      } catch {
        result(FlutterError(code: "session_failed", message: error.localizedDescription, details: nil))
      }
    case "stopSession":
      recorder.stopSession()
      result(nil)
    case "startRecording":
      guard let path = args["directory"] as? String, !path.isEmpty else {
        result(FlutterError(code: "io_error", message: "directory is required", details: nil))
        return
      }
      recorder.startRecording(directory: URL(fileURLWithPath: path, isDirectory: true),
                              depth: args["depth"] as? Bool ?? true,
                              everyNth: args["depth_every_nth"] as? Int ?? 3) { err in
        DispatchQueue.main.async { result(err.map(Self.error)) }
      }
    case "stopRecording":
      recorder.stopRecording { r in
        DispatchQueue.main.async {
          switch r {
          case .success(let summary): result(summary)
          case .failure(let e): result(Self.error(e))
          }
        }
      }
    case "cancelRecording":
      recorder.cancelRecording { DispatchQueue.main.async { result(nil) } }
    case "hitTest":
      guard let x = args["x"] as? Double, let y = args["y"] as? Double, let preview = factory?.current else {
        result(nil)
        return
      }
      result(preview.hitTest(nx: CGFloat(x), ny: CGFloat(y)))
    case "addMarker":
      if let p = args["point"] as? [Double], p.count == 3 { factory?.current?.addMarker(p) }
      result(nil)
    case "clearMarkers":
      factory?.current?.clearMarkers()
      result(nil)
    case "freeDiskBytes":
      result(ARRecorder.freeDiskBytes(args["path"] as? String ?? NSTemporaryDirectory()))
    case "excludeFromBackup":
      guard let path = args["path"] as? String else {
        result(nil)
        return
      }
      var url = URL(fileURLWithPath: path, isDirectory: true)
      var values = URLResourceValues()
      values.isExcludedFromBackup = true
      do {
        try url.setResourceValues(values)
        result(nil)
      } catch {
        result(FlutterError(code: "io_error", message: error.localizedDescription, details: nil))
      }
    default:
      result(FlutterMethodNotImplemented)
    }
  }

  public func onListen(withArguments arguments: Any?, eventSink events: @escaping FlutterEventSink) -> FlutterError? {
    sink = events
    return nil
  }

  public func onCancel(withArguments arguments: Any?) -> FlutterError? {
    sink = nil
    return nil
  }
}
