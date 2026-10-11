/// Dart API of the native ARKit (iOS) / ARCore (Android) walkthrough recorder.
///
/// The native side owns the AR session, the camera preview and the encoders. While recording it writes into a
/// capture directory:
///
/// * `video.mp4` — H.264, sensor (landscape) orientation, ~30 fps;
/// * `frames.jsonl` — one line per *encoded* video frame: camera-to-world pose (column-major 4×4, OpenGL axes),
///   intrinsics in video pixels, tracking state and the depth file names;
/// * `depth/NNNNNN.png` (16-bit millimetres) and, on iOS LiDAR devices, `depth/NNNNNN_conf.png`.
///
/// Telemetry (~10 Hz) drives the Dart guidance engine (speed, tracking, light, coverage).
library;

import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/gestures.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';

const String _viewType = 'sdt_ar_capture/preview';

List<double> _doubles(Object? v) => v is List ? [for (final e in v) (e as num).toDouble()] : const <double>[];

List<int> _ints(Object? v) => v is List ? [for (final e in v) (e as num).toInt()] : const <int>[];

double? _optDouble(Object? v) => v is num ? v.toDouble() : null;

/// What this device can record.
@immutable
class ArCapabilities {
  const ArCapabilities({
    required this.platform,
    required this.arSupported,
    required this.hasLidar,
    required this.hasDepthApi,
    required this.model,
    required this.os,
    this.unsupportedReason,
  });

  factory ArCapabilities.fromMap(Map<Object?, Object?> m) => ArCapabilities(
        platform: m['platform'] as String? ?? 'unknown',
        arSupported: m['ar_supported'] as bool? ?? false,
        hasLidar: m['has_lidar'] as bool? ?? false,
        hasDepthApi: m['has_depth_api'] as bool? ?? false,
        model: m['model'] as String? ?? 'unknown',
        os: m['os'] as String? ?? 'unknown',
        unsupportedReason: m['unsupported_reason'] as String?,
      );

  static const unsupported = ArCapabilities(
      platform: 'unknown', arSupported: false, hasLidar: false, hasDepthApi: false, model: 'unknown', os: 'unknown');

  /// `ios` | `android`.
  final String platform;

  /// ARKit world tracking / ARCore is available (on Android: possibly after installing Google Play Services for AR).
  final bool arSupported;

  /// iPhone/iPad Pro LiDAR scanner (scene depth).
  final bool hasLidar;

  /// Any per-frame depth: LiDAR scene depth (iOS) or the ARCore Depth API (Android).
  final bool hasDepthApi;
  final String model;
  final String os;
  final String? unsupportedReason;

  Map<String, Object?> toMap() => {
        'platform': platform,
        'ar_supported': arSupported,
        'has_lidar': hasLidar,
        'has_depth_api': hasDepthApi,
        'model': model,
        'os': os,
        'unsupported_reason': unsupportedReason,
      };
}

/// A message from the native recorder.
sealed class ArMessage {
  const ArMessage();
}

/// One telemetry sample (~10 Hz).
@immutable
class ArTelemetry extends ArMessage {
  const ArTelemetry({
    required this.ts,
    required this.pose,
    required this.intrinsics,
    required this.imageSize,
    required this.tracking,
    this.t,
    this.trackingReason,
    this.light,
    this.lightUnit = 'lumen',
    this.floorY,
    this.points = const <double>[],
    this.recording = false,
    this.frames = 0,
    this.depthFrames = 0,
    this.dropped = 0,
    this.thermal,
    this.freeBytes,
  });

  factory ArTelemetry.fromMap(Map<Object?, Object?> m) => ArTelemetry(
        ts: (m['ts'] as num?)?.toDouble() ?? 0,
        t: _optDouble(m['t']),
        pose: _doubles(m['pose']),
        intrinsics: _doubles(m['intrinsics']),
        imageSize: _ints(m['image_size']),
        tracking: m['tracking'] as String? ?? 'not_available',
        trackingReason: m['tracking_reason'] as String?,
        light: _optDouble(m['light']),
        lightUnit: m['light_unit'] as String? ?? 'lumen',
        floorY: _optDouble(m['floor_y']),
        points: _doubles(m['points']),
        recording: m['recording'] as bool? ?? false,
        frames: (m['frames'] as num?)?.toInt() ?? 0,
        depthFrames: (m['depth_frames'] as num?)?.toInt() ?? 0,
        dropped: (m['dropped'] as num?)?.toInt() ?? 0,
        thermal: m['thermal'] as String?,
        freeBytes: (m['free_bytes'] as num?)?.toInt(),
      );

  /// Device AR timestamp (s, monotonic).
  final double ts;

  /// Seconds since the first recorded frame; null while not recording.
  final double? t;

  /// Camera-to-world 4×4, column-major, OpenGL camera axes (+X right, +Y up, −Z forward), world +Y up.
  final List<double> pose;

  /// fx, fy, cx, cy in image pixels (sensor orientation).
  final List<double> intrinsics;

  /// [width, height] of the camera image.
  final List<int> imageSize;

  /// `normal` | `limited` | `not_available`.
  final String tracking;

  /// `excessive_motion` | `insufficient_features` | `initializing` | `relocalizing` | `insufficient_light` | …
  final String? trackingReason;

  /// Ambient light: lumens (ARKit, ~1000 = well lit) or pixel intensity 0–1 (ARCore).
  final double? light;
  final String lightUnit;

  /// Height (world Y) of the lowest detected horizontal plane below the camera, if any.
  final double? floorY;

  /// A sample of tracked feature points, flattened as x, y, z triplets (world coordinates).
  final List<double> points;
  final bool recording;

  /// Frames written to the video so far.
  final int frames;
  final int depthFrames;

  /// Frames skipped because the encoder was busy.
  final int dropped;

  /// `nominal` | `fair` | `serious` | `critical` (null when the OS does not report it).
  final String? thermal;

  /// Free bytes on the volume holding the capture directory.
  final int? freeBytes;

  bool get isNormal => tracking == 'normal';
}

/// Session-level event: `interrupted`, `interruption_ended`, `error`, `recording_failed`, `paused`, `resumed`.
@immutable
class ArSessionEvent extends ArMessage {
  const ArSessionEvent(this.type, [this.message, this.autoStopped = false]);

  final String type;
  final String? message;

  /// The native side finalised the recording itself (app sent to the background); fetch the result with
  /// [ArCapture.stopRecording].
  final bool autoStopped;
}

/// Summary returned when a recording is finalised.
@immutable
class ArRecordingResult {
  const ArRecordingResult({
    required this.directory,
    required this.videoFile,
    required this.frames,
    required this.depthFrames,
    required this.durationS,
    required this.width,
    required this.height,
    required this.fps,
    this.codec = 'h264',
    this.dropped = 0,
    this.depthSource,
    this.depthWidth,
    this.depthHeight,
    this.depthEveryNth = 3,
    this.depthDisabledReason,
  });

  factory ArRecordingResult.fromMap(Map<Object?, Object?> m) => ArRecordingResult(
        directory: m['directory'] as String,
        videoFile: m['video_file'] as String? ?? 'video.mp4',
        frames: (m['frames'] as num?)?.toInt() ?? 0,
        depthFrames: (m['depth_frames'] as num?)?.toInt() ?? 0,
        durationS: (m['duration_s'] as num?)?.toDouble() ?? 0,
        width: (m['width'] as num?)?.toInt() ?? 0,
        height: (m['height'] as num?)?.toInt() ?? 0,
        fps: (m['fps'] as num?)?.toDouble() ?? 30,
        codec: m['codec'] as String? ?? 'h264',
        dropped: (m['dropped'] as num?)?.toInt() ?? 0,
        depthSource: m['depth_source'] as String?,
        depthWidth: (m['depth_width'] as num?)?.toInt(),
        depthHeight: (m['depth_height'] as num?)?.toInt(),
        depthEveryNth: (m['depth_every_nth'] as num?)?.toInt() ?? 3,
        depthDisabledReason: m['depth_disabled_reason'] as String?,
      );

  final String directory;
  final String videoFile;
  final int frames;
  final int depthFrames;
  final double durationS;
  final int width;
  final int height;
  final double fps;
  final String codec;
  final int dropped;

  /// `lidar` | `arcore_depth` | null.
  final String? depthSource;
  final int? depthWidth;
  final int? depthHeight;
  final int depthEveryNth;

  /// Why depth was switched off mid-recording (e.g. the depth image does not match the camera aspect ratio).
  final String? depthDisabledReason;

  bool get hasDepth => depthFrames > 0 && depthSource != null;

  Map<String, Object?> toMap() => {
        'directory': directory,
        'video_file': videoFile,
        'frames': frames,
        'depth_frames': depthFrames,
        'duration_s': durationS,
        'width': width,
        'height': height,
        'fps': fps,
        'codec': codec,
        'dropped': dropped,
        'depth_source': depthSource,
        'depth_width': depthWidth,
        'depth_height': depthHeight,
        'depth_every_nth': depthEveryNth,
        'depth_disabled_reason': depthDisabledReason,
      };
}

/// Facade over the platform channels. Error codes of [PlatformException]s: `unsupported`, `arcore_not_installed`,
/// `camera_permission`, `camera_unavailable`, `session_failed`, `not_recording`, `already_recording`, `no_frames`,
/// `io_error`, `encoder_failed`.
class ArCapture {
  ArCapture._();

  static final ArCapture instance = ArCapture._();
  static const MethodChannel _method = MethodChannel('sdt_ar_capture');
  static const EventChannel _events = EventChannel('sdt_ar_capture/telemetry');

  Stream<ArMessage>? _messages;

  /// Telemetry samples and session events. Broadcast; listening starts the native telemetry stream.
  Stream<ArMessage> get messages => _messages ??= _events.receiveBroadcastStream().expand((Object? e) {
        if (e is! Map) return const <ArMessage>[];
        final m = e.cast<Object?, Object?>();
        final type = m['type'] as String?;
        if (type == null || type == 'telemetry') return <ArMessage>[ArTelemetry.fromMap(m)];
        return <ArMessage>[ArSessionEvent(type, m['message'] as String?, m['auto_stopped'] == true)];
      }).asBroadcastStream();

  Future<ArCapabilities> capabilities() async {
    if (!(defaultTargetPlatform == TargetPlatform.iOS || defaultTargetPlatform == TargetPlatform.android) || kIsWeb) {
      return ArCapabilities.unsupported;
    }
    final m = await _method.invokeMapMethod<Object?, Object?>('capabilities');
    return m == null ? ArCapabilities.unsupported : ArCapabilities.fromMap(m);
  }

  /// Android: checks for (and offers to install) Google Play Services for AR. Returns `ready`, `install_requested`
  /// (the Play Store was opened — call again when the app resumes), `unsupported` or `declined`. iOS: `ready` or
  /// `unsupported`.
  Future<String> ensureInstalled({bool userRequested = true}) async =>
      await _method.invokeMethod<String>('ensureInstalled', <String, Object?>{'user_requested': userRequested}) ??
      'unsupported';

  /// Starts tracking and the preview (no recording yet). [depth] enables LiDAR / ARCore depth when available.
  Future<void> startSession({bool depth = true}) =>
      _method.invokeMethod<void>('startSession', <String, Object?>{'depth': depth});

  Future<void> stopSession() => _method.invokeMethod<void>('stopSession');

  /// Starts writing a capture into [directory] (must exist and be empty).
  Future<void> startRecording({required String directory, bool depth = true, int depthEveryNth = 3}) =>
      _method.invokeMethod<void>('startRecording',
          <String, Object?>{'directory': directory, 'depth': depth, 'depth_every_nth': depthEveryNth});

  /// Finalises the files (waits for the encoder to flush).
  Future<ArRecordingResult> stopRecording() async {
    final m = await _method.invokeMapMethod<Object?, Object?>('stopRecording');
    if (m == null) throw PlatformException(code: 'no_frames', message: 'nothing was recorded');
    return ArRecordingResult.fromMap(m);
  }

  /// Stops and deletes what was written.
  Future<void> cancelRecording() => _method.invokeMethod<void>('cancelRecording');

  /// Ray-casts from a normalised preview position (0–1, origin top-left) into the AR world. Returns [x, y, z] in
  /// world coordinates or null if nothing was hit.
  Future<List<double>?> hitTest(double nx, double ny) async {
    final r = await _method.invokeListMethod<num>('hitTest', <String, Object?>{'x': nx, 'y': ny});
    return r == null || r.length != 3 ? null : [for (final e in r) e.toDouble()];
  }

  /// Shows a small marker at a world point in the preview (iOS; no-op on Android).
  Future<void> addMarker(List<double> p) => _method.invokeMethod<void>('addMarker', <String, Object?>{'point': p});

  Future<void> clearMarkers() => _method.invokeMethod<void>('clearMarkers');

  Future<int?> freeDiskBytes(String path) =>
      _method.invokeMethod<int>('freeDiskBytes', <String, Object?>{'path': path});

  /// iOS: keeps large capture files out of iCloud/iTunes backups. No-op elsewhere.
  Future<void> excludeFromBackup(String path) =>
      _method.invokeMethod<void>('excludeFromBackup', <String, Object?>{'path': path});
}

/// Native camera preview of the running AR session. Put Flutter overlays above it in a [Stack].
class ArPreview extends StatelessWidget {
  const ArPreview({super.key});

  @override
  Widget build(BuildContext context) {
    switch (defaultTargetPlatform) {
      case TargetPlatform.iOS:
        return const UiKitView(
          viewType: _viewType,
          creationParamsCodec: StandardMessageCodec(),
          hitTestBehavior: PlatformViewHitTestBehavior.transparent,
        );
      case TargetPlatform.android:
        // Hybrid composition: the preview is a GLSurfaceView, which texture-layer composition cannot host.
        return PlatformViewLink(
          viewType: _viewType,
          surfaceFactory: (context, controller) => AndroidViewSurface(
            controller: controller as AndroidViewController,
            gestureRecognizers: const <Factory<OneSequenceGestureRecognizer>>{},
            hitTestBehavior: PlatformViewHitTestBehavior.transparent,
          ),
          onCreatePlatformView: (params) => PlatformViewsService.initExpensiveAndroidView(
            id: params.id,
            viewType: _viewType,
            layoutDirection: TextDirection.ltr,
            creationParams: const <String, Object?>{},
            creationParamsCodec: const StandardMessageCodec(),
            onFocus: () => params.onFocusChanged(true),
          )
            ..addOnPlatformViewCreatedListener(params.onPlatformViewCreated)
            ..create(),
        );
      default:
        return const ColoredBox(color: Color(0xFF000000));
    }
  }
}
