import AVFoundation
import CoreVideo
import Foundation

enum AppendResult {
  case ok
  case notReady
  case failed(String)
}

/// H.264 MP4 writer fed with ARKit's captured pixel buffers (sensor orientation, no rotation transform).
final class VideoWriter {
  private let writer: AVAssetWriter
  private let input: AVAssetWriterInput
  private let adaptor: AVAssetWriterInputPixelBufferAdaptor
  private var started = false

  init(url: URL, width: Int, height: Int, fps: Int) throws {
    try? FileManager.default.removeItem(at: url)
    writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
    // ~0.12 bit per pixel: 1920×1440 @ 30 fps ≈ 10 Mbit/s, i.e. ~1.5 GB for a 20-minute walkthrough.
    let bitrate = max(4_000_000, min(20_000_000, Int(Double(width * height * fps) * 0.12)))
    let compression: [String: Any] = [
      AVVideoAverageBitRateKey: bitrate,
      AVVideoExpectedSourceFrameRateKey: fps,
      AVVideoMaxKeyFrameIntervalKey: fps,
      AVVideoProfileLevelKey: AVVideoProfileLevelH264HighAutoLevel,
    ]
    let settings: [String: Any] = [
      AVVideoCodecKey: AVVideoCodecType.h264,
      AVVideoWidthKey: width,
      AVVideoHeightKey: height,
      AVVideoCompressionPropertiesKey: compression,
    ]
    input = AVAssetWriterInput(mediaType: .video, outputSettings: settings)
    input.expectsMediaDataInRealTime = true
    adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: nil)
    guard writer.canAdd(input) else { throw RecorderError.encoder("the H.264 encoder rejected \(width)×\(height)") }
    writer.add(input)
  }

  /// Appends one frame. `time` is relative to the first recorded frame.
  func append(_ buffer: CVPixelBuffer, at time: CMTime) -> AppendResult {
    if !started {
      guard writer.startWriting() else {
        return .failed(writer.error?.localizedDescription ?? "the video writer could not start")
      }
      writer.startSession(atSourceTime: time)
      started = true
    }
    if writer.status == .failed { return .failed(writer.error?.localizedDescription ?? "video encoding failed") }
    guard input.isReadyForMoreMediaData else { return .notReady }
    if !adaptor.append(buffer, withPresentationTime: time) {
      if writer.status == .failed { return .failed(writer.error?.localizedDescription ?? "video encoding failed") }
      return .notReady
    }
    return .ok
  }

  /// Finalises the file. The completion receives an error message or nil.
  func finish(_ completion: @escaping (String?) -> Void) {
    guard started, writer.status == .writing else {
      if started { writer.cancelWriting() }
      completion(writer.error?.localizedDescription ?? "no video frames were recorded")
      return
    }
    input.markAsFinished()
    writer.finishWriting { [writer] in
      completion(writer.status == .completed ? nil : (writer.error?.localizedDescription ?? "video finalisation failed"))
    }
  }

  func cancel() {
    if started && writer.status == .writing { writer.cancelWriting() }
  }
}
