import ARKit
import AVFoundation
import Foundation
import UIKit

enum RecorderError: Error {
  case unsupported(String)
  case notRunning
  case alreadyRecording
  case notRecording
  case noFrames
  case io(String)
  case encoder(String)

  var code: String {
    switch self {
    case .unsupported: return "unsupported"
    case .notRunning: return "session_failed"
    case .alreadyRecording: return "already_recording"
    case .notRecording: return "not_recording"
    case .noFrames: return "no_frames"
    case .io: return "io_error"
    case .encoder: return "encoder_failed"
    }
  }

  var message: String {
    switch self {
    case .unsupported(let m), .io(let m), .encoder(let m): return m
    case .notRunning: return "The AR session is not running."
    case .alreadyRecording: return "A recording is already in progress."
    case .notRecording: return "No recording is in progress."
    case .noFrames: return "Nothing was recorded — wait until tracking has started."
    }
  }
}

typealias RecordingCompletion = (Result<[String: Any], RecorderError>) -> Void

private func fmt(_ v: Double, _ digits: Int) -> String { String(format: "%.\(digits)f", v) }

/// Owns the ARKit session and writes the capture bundle (video.mp4, frames.jsonl, depth/*.png).
///
/// Invariant: line *i* of frames.jsonl describes the *i*-th frame appended to the video — a frame the encoder
/// cannot take is dropped from both.
final class ARRecorder: NSObject, ARSessionDelegate {
  let session = ARSession()
  private let queue = DispatchQueue(label: "com.spatialtwin.sdt_ar_capture.recorder", qos: .userInitiated)
  private let targetInterval: TimeInterval = 1.0 / 30.0

  /// Telemetry and session events; always invoked on the main thread.
  var onMessage: (([String: Any]) -> Void)?

  private var running = false  // main thread only

  // State below is confined to `queue`.
  private var recording = false
  private var finishing = false
  private var directory: URL?
  private var video: VideoWriter?
  private var frames: FileHandle?
  private var frameCount = 0
  private var depthCount = 0
  private var dropped = 0
  private var firstTs: TimeInterval?
  private var lastTs: TimeInterval = -1
  private var depthEnabled = false
  private var depthEveryNth = 3
  private var depthSize: (Int, Int)?
  private var imageSize: (Int, Int) = (0, 0)
  private var lastTelemetry: TimeInterval = 0
  private var lastFreeCheck: TimeInterval = -10
  private var freeBytes: Int64?
  private var pendingResult: Result<[String: Any], RecorderError>?
  private var waiters: [RecordingCompletion] = []

  override init() {
    super.init()
    session.delegate = self
    session.delegateQueue = queue
    NotificationCenter.default.addObserver(self, selector: #selector(didEnterBackground),
                                           name: UIApplication.didEnterBackgroundNotification, object: nil)
  }

  deinit { NotificationCenter.default.removeObserver(self) }

  // MARK: - Capabilities

  static func capabilities() -> [String: Any] {
    var lidar = false
    if #available(iOS 14.0, *) { lidar = ARWorldTrackingConfiguration.supportsFrameSemantics(.sceneDepth) }
    let supported = ARWorldTrackingConfiguration.isSupported
    var out: [String: Any] = [
      "platform": "ios", "ar_supported": supported, "has_lidar": lidar, "has_depth_api": lidar,
      "model": deviceModel(), "os": "iOS \(UIDevice.current.systemVersion)",
    ]
    if !supported { out["unsupported_reason"] = "This device does not support ARKit world tracking." }
    return out
  }

  static func deviceModel() -> String {
    var info = utsname()
    uname(&info)
    return Mirror(reflecting: info.machine).children.reduce(into: "") { acc, el in
      if let v = el.value as? Int8, v != 0 { acc.append(Character(UnicodeScalar(UInt8(v)))) }
    }
  }

  static func freeDiskBytes(_ path: String) -> Int64? {
    let url = URL(fileURLWithPath: path)
    if let v = try? url.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey]),
       let c = v.volumeAvailableCapacityForImportantUsage {
      return c
    }
    if let attrs = try? FileManager.default.attributesOfFileSystem(forPath: path),
       let n = attrs[.systemFreeSize] as? NSNumber {
      return n.int64Value
    }
    return nil
  }

  // MARK: - Session

  /// Call on the main thread.
  func startSession(depth: Bool) throws {
    guard ARWorldTrackingConfiguration.isSupported else {
      throw RecorderError.unsupported("This device does not support ARKit world tracking.")
    }
    let config = ARWorldTrackingConfiguration()
    config.worldAlignment = .gravity
    config.planeDetection = [.horizontal]
    config.isLightEstimationEnabled = true
    config.isAutoFocusEnabled = true  // intrinsics are recorded per frame, so focus changes are accounted for
    if #available(iOS 14.0, *), depth, ARWorldTrackingConfiguration.supportsFrameSemantics(.sceneDepth) {
      config.frameSemantics.insert(.sceneDepth)
    }
    // 30 fps, at most 1920 px wide (4K would make uploads impractical), largest such resolution.
    let formats = ARWorldTrackingConfiguration.supportedVideoFormats.filter {
      $0.framesPerSecond == 30 && $0.imageResolution.width <= 1920
    }
    if let best = formats.max(by: {
      $0.imageResolution.width * $0.imageResolution.height < $1.imageResolution.width * $1.imageResolution.height
    }) {
      config.videoFormat = best
    }
    session.run(config, options: [.resetTracking, .removeExistingAnchors])
    running = true
    UIApplication.shared.isIdleTimerDisabled = true  // a walkthrough has no touches; never let the screen lock
  }

  /// Call on the main thread.
  func stopSession() {
    queue.async { if self.recording { self.abort(reason: "The AR session was stopped.") } }
    session.pause()
    running = false
    UIApplication.shared.isIdleTimerDisabled = false
  }

  // MARK: - Recording

  func startRecording(directory: URL, depth: Bool, everyNth: Int, completion: @escaping (RecorderError?) -> Void) {
    guard running else {
      completion(.notRunning)
      return
    }
    queue.async {
      if self.recording || self.finishing {
        completion(.alreadyRecording)
        return
      }
      do {
        let fm = FileManager.default
        try fm.createDirectory(at: directory, withIntermediateDirectories: true)
        let framesURL = directory.appendingPathComponent("frames.jsonl")
        guard fm.createFile(atPath: framesURL.path, contents: nil) else {
          throw RecorderError.io("Cannot create \(framesURL.lastPathComponent).")
        }
        let handle = try FileHandle(forWritingTo: framesURL)
        if depth {
          try fm.createDirectory(at: directory.appendingPathComponent("depth", isDirectory: true),
                                 withIntermediateDirectories: true)
        }
        self.discardPending()
        self.directory = directory
        self.frames = handle
        self.video = nil  // created on the first frame, when the pixel size is known
        self.depthEnabled = depth
        self.depthEveryNth = max(1, everyNth)
        self.frameCount = 0
        self.depthCount = 0
        self.dropped = 0
        self.firstTs = nil
        self.lastTs = -1
        self.depthSize = nil
        self.recording = true
        completion(nil)
      } catch let e as RecorderError {
        completion(e)
      } catch {
        completion(.io(error.localizedDescription))
      }
    }
  }

  func stopRecording(_ completion: @escaping RecordingCompletion) {
    queue.async {
      if self.finishing {
        self.waiters.append(completion)
      } else if !self.recording, let pending = self.pendingResult {
        self.pendingResult = nil
        completion(pending)
      } else {
        self.finishRecording(completion)
      }
    }
  }

  func cancelRecording(_ completion: @escaping () -> Void) {
    queue.async {
      if self.recording {
        self.recording = false
        self.video?.cancel()
        self.video = nil
        try? self.frames?.close()
        self.frames = nil
        if let d = self.directory { try? FileManager.default.removeItem(at: d) }
      }
      self.discardPending()
      completion()
    }
  }

  /// Runs on `queue`.
  private func discardPending() {
    if case .success(let s)? = pendingResult, let path = s["directory"] as? String {
      try? FileManager.default.removeItem(atPath: path)
    }
    pendingResult = nil
  }

  /// Runs on `queue`. Delivers the result to `completion` and to anyone who asked while finalising; if nobody is
  /// waiting (automatic stop), keeps it for the next `stopRecording` call.
  private func finishRecording(_ completion: RecordingCompletion?, after: (() -> Void)? = nil) {
    let deliver: (Result<[String: Any], RecorderError>) -> Void = { r in
      let all = (completion.map { [$0] } ?? []) + self.waiters
      self.waiters.removeAll()
      if all.isEmpty { self.pendingResult = r } else { all.forEach { $0(r) } }
      after?()
    }
    guard recording else {
      deliver(.failure(.notRecording))
      return
    }
    recording = false
    try? frames?.close()
    frames = nil
    guard let video = video, frameCount > 0, let dir = directory, let first = firstTs else {
      self.video?.cancel()
      self.video = nil
      if let d = directory { try? FileManager.default.removeItem(at: d) }
      deliver(.failure(.noFrames))
      return
    }
    self.video = nil
    finishing = true
    let duration = lastTs - first + targetInterval
    var summary: [String: Any] = [
      "directory": dir.path, "video_file": "video.mp4", "frames": frameCount, "depth_frames": depthCount,
      "duration_s": duration, "width": imageSize.0, "height": imageSize.1,
      "fps": Double(frameCount) / max(duration, 0.001), "codec": "h264", "dropped": dropped,
      "depth_every_nth": depthEveryNth,
    ]
    if depthCount > 0, let ds = depthSize {
      summary["depth_source"] = "lidar"
      summary["depth_width"] = ds.0
      summary["depth_height"] = ds.1
    }
    video.finish { error in
      self.queue.async {
        self.finishing = false
        if let error = error {
          deliver(.failure(.encoder("The video could not be finalised: \(error)")))
        } else {
          deliver(.success(summary))
        }
      }
    }
  }

  /// Runs on `queue`: stops, deletes the partial files and tells Dart why.
  private func abort(reason: String) {
    guard recording else { return }
    recording = false
    video?.cancel()
    video = nil
    try? frames?.close()
    frames = nil
    if let d = directory { try? FileManager.default.removeItem(at: d) }
    post(["type": "recording_failed", "message": reason])
  }

  /// iOS suspends the camera in the background: finalise what was recorded while we still may run.
  @objc private func didEnterBackground() {
    let app = UIApplication.shared
    var task = UIBackgroundTaskIdentifier.invalid
    let end = {
      DispatchQueue.main.async {
        if task != .invalid {
          app.endBackgroundTask(task)
          task = .invalid
        }
      }
    }
    task = app.beginBackgroundTask(withName: "sdt.capture.finalize") { end() }
    queue.async {
      guard self.recording else {
        end()
        return
      }
      self.finishRecording(nil) {
        self.post(["type": "interrupted", "auto_stopped": true,
                   "message": "Recording stopped because the app went to the background."])
        end()
      }
    }
  }

  // MARK: - ARSessionDelegate (on `queue`)

  func session(_ session: ARSession, didUpdate frame: ARFrame) {
    if recording { record(frame) }
    telemetry(frame)
  }

  func sessionWasInterrupted(_ session: ARSession) {
    post(["type": "interrupted", "message": "The camera was interrupted."])
  }

  func sessionInterruptionEnded(_ session: ARSession) {
    post(["type": "interruption_ended"])
  }

  func sessionShouldAttemptRelocalization(_ session: ARSession) -> Bool { true }

  func session(_ session: ARSession, didFailWithError error: Error) {
    abort(reason: "The AR session failed: \(error.localizedDescription)")
    post(["type": "error", "message": error.localizedDescription])
  }

  private func record(_ frame: ARFrame) {
    let ts = frame.timestamp
    if lastTs >= 0 && ts - lastTs < targetInterval * 0.8 { return }  // formats faster than 30 fps
    guard let dir = directory else { return }
    let buffer = frame.capturedImage
    let w = CVPixelBufferGetWidth(buffer)
    let h = CVPixelBufferGetHeight(buffer)
    if video == nil {
      do {
        video = try VideoWriter(url: dir.appendingPathComponent("video.mp4"), width: w, height: h, fps: 30)
        imageSize = (w, h)
      } catch {
        abort(reason: "Could not start the video encoder: \(error.localizedDescription)")
        return
      }
    }
    guard let video = video else { return }
    if w != imageSize.0 || h != imageSize.1 {
      dropped += 1
      return
    }
    let first = firstTs ?? ts
    let t = ts - first
    switch video.append(buffer, at: CMTime(seconds: t, preferredTimescale: 90_000)) {
    case .ok:
      break
    case .notReady:
      dropped += 1
      return
    case .failed(let message):
      abort(reason: "Video encoding failed: \(message)")
      return
    }
    firstTs = first
    lastTs = ts
    let i = frameCount
    frameCount += 1

    let cam = frame.camera
    let (tracking, reason) = Self.tracking(cam.trackingState)
    var line = "{\"i\":\(i),\"t\":\(fmt(t, 6)),\"ts\":\(fmt(ts, 6)),\"pose\":["
    line += Self.pose(cam.transform).map { fmt($0, 6) }.joined(separator: ",")
    line += "],\"intrinsics\":[" + Self.intrinsics(cam.intrinsics).map { fmt($0, 4) }.joined(separator: ",")
    line += "],\"image_size\":[\(w),\(h)],\"tracking\":\"\(tracking)\""
    if let reason = reason { line += ",\"tracking_reason\":\"\(reason)\"" }
    if depthEnabled && i % depthEveryNth == 0, #available(iOS 14.0, *), let depth = frame.sceneDepth {
      let name = String(format: "depth/%06d.png", i)
      do {
        try DepthPNG.writeDepth(depth.depthMap, to: dir.appendingPathComponent(name))
        line += ",\"depth\":\"\(name)\""
        if let conf = depth.confidenceMap {
          let confName = String(format: "depth/%06d_conf.png", i)
          if (try? DepthPNG.writeConfidence(conf, to: dir.appendingPathComponent(confName))) != nil {
            line += ",\"depth_conf\":\"\(confName)\""
          }
        }
        depthCount += 1
        if depthSize == nil {
          depthSize = (CVPixelBufferGetWidth(depth.depthMap), CVPixelBufferGetHeight(depth.depthMap))
        }
      } catch {
        // A frame without depth is still a valid frame.
      }
    }
    line += "}\n"
    do {
      guard let handle = frames else { throw RecorderError.io("frames.jsonl is not open") }
      let data = Data(line.utf8)
      if #available(iOS 13.4, *) {
        try handle.write(contentsOf: data)
      } else {
        handle.write(data)
      }
    } catch {
      abort(reason: "Could not write frames.jsonl (is the storage full?): \(error.localizedDescription)")
    }
  }

  private func telemetry(_ frame: ARFrame) {
    let ts = frame.timestamp
    guard ts - lastTelemetry >= 0.1 else { return }
    lastTelemetry = ts
    let cam = frame.camera
    let (tracking, reason) = Self.tracking(cam.trackingState)
    var m: [String: Any] = [
      "type": "telemetry", "ts": ts, "pose": Self.pose(cam.transform), "intrinsics": Self.intrinsics(cam.intrinsics),
      "image_size": [Int(cam.imageResolution.width), Int(cam.imageResolution.height)],
      "tracking": tracking, "recording": recording, "frames": frameCount, "depth_frames": depthCount,
      "dropped": dropped, "light_unit": "lumen", "thermal": Self.thermal(),
    ]
    if let reason = reason { m["tracking_reason"] = reason }
    if let light = frame.lightEstimate?.ambientIntensity { m["light"] = Double(light) }
    if recording, let first = firstTs, lastTs >= 0 { m["t"] = lastTs - first }
    if let floor = Self.floorHeight(frame) { m["floor_y"] = floor }
    if let pts = frame.rawFeaturePoints?.points, !pts.isEmpty {
      let step = max(1, pts.count / 64)
      var flat: [Double] = []
      flat.reserveCapacity(64 * 3)
      var k = 0
      while k < pts.count && flat.count < 64 * 3 {
        let p = pts[k]
        flat.append(contentsOf: [Double(p.x), Double(p.y), Double(p.z)])
        k += step
      }
      m["points"] = flat
    }
    if ts - lastFreeCheck > 2 {
      lastFreeCheck = ts
      freeBytes = Self.freeDiskBytes(directory?.deletingLastPathComponent().path ?? NSTemporaryDirectory())
    }
    if let free = freeBytes { m["free_bytes"] = free }
    post(m)
  }

  private func post(_ m: [String: Any]) {
    DispatchQueue.main.async { [weak self] in self?.onMessage?(m) }
  }

  // MARK: - Conversions

  /// Camera-to-world, column-major (simd matrices are stored by columns).
  static func pose(_ m: simd_float4x4) -> [Double] {
    [m.columns.0, m.columns.1, m.columns.2, m.columns.3].flatMap {
      [Double($0.x), Double($0.y), Double($0.z), Double($0.w)]
    }
  }

  /// fx, fy, cx, cy in captured-image pixels.
  static func intrinsics(_ k: simd_float3x3) -> [Double] {
    [Double(k.columns.0.x), Double(k.columns.1.y), Double(k.columns.2.x), Double(k.columns.2.y)]
  }

  static func tracking(_ state: ARCamera.TrackingState) -> (String, String?) {
    switch state {
    case .normal:
      return ("normal", nil)
    case .notAvailable:
      return ("not_available", nil)
    case .limited(let reason):
      switch reason {
      case .excessiveMotion: return ("limited", "excessive_motion")
      case .insufficientFeatures: return ("limited", "insufficient_features")
      case .initializing: return ("limited", "initializing")
      case .relocalizing: return ("limited", "relocalizing")
      @unknown default: return ("limited", "unknown")
      }
    }
  }

  static func thermal() -> String {
    switch ProcessInfo.processInfo.thermalState {
    case .nominal: return "nominal"
    case .fair: return "fair"
    case .serious: return "serious"
    case .critical: return "critical"
    @unknown default: return "nominal"
    }
  }

  /// World Y of the floor: a plane classified as floor, else the lowest horizontal plane ≥ 0.9 m below the camera
  /// (table tops are usually 0.4–0.8 m below a hand-held phone).
  static func floorHeight(_ frame: ARFrame) -> Double? {
    let camY = frame.camera.transform.columns.3.y
    var classified: Float?
    var lowest: Float?
    for anchor in frame.anchors {
      guard let plane = anchor as? ARPlaneAnchor, plane.alignment == .horizontal else { continue }
      let y = plane.transform.columns.3.y
      guard y < camY - 0.5 else { continue }
      if ARPlaneAnchor.isClassificationSupported, case .floor = plane.classification {
        classified = min(classified ?? y, y)
      }
      if y < camY - 0.9 { lowest = min(lowest ?? y, y) }
    }
    return (classified ?? lowest).map { Double($0) }
  }
}
