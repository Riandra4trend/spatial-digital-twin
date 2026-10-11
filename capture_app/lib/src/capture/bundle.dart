import 'dart:convert';
import 'dart:io';
import 'dart:isolate';

import 'package:sdt_ar_capture/sdt_ar_capture.dart';

import '../util.dart';
import 'scale_reference.dart';
import 'stored_zip.dart';

/// A file that will be uploaded.
class BundleFile {
  const BundleFile({required this.name, required this.path, required this.size});

  factory BundleFile.fromJson(Map<String, dynamic> j) =>
      BundleFile(name: j['name'] as String, path: j['path'] as String, size: (j['size'] as num).toInt());

  final String name;
  final String path;
  final int size;

  Map<String, dynamic> toJson() => {'name': name, 'path': path, 'size': size};
}

/// A finished capture ready for the upload queue.
class CaptureBundle {
  const CaptureBundle({
    required this.directory,
    required this.kind,
    required this.files,
    this.manifest,
    this.scaleReference,
  });

  final String directory;

  /// `phone_capture` (AR) or `video_upload` (plain video, DT-FR-04).
  final String kind;
  final List<BundleFile> files;
  final Map<String, dynamic>? manifest;
  final Map<String, dynamic>? scaleReference;

  int get totalBytes => files.fold(0, (s, f) => s + f.size);
}

String joinPath(String a, String b) => a.endsWith(Platform.pathSeparator) || a.endsWith('/') ? '$a$b' : '$a/$b';

/// `manifest.json` per docs/CAPTURE_BUNDLE.md §2.
Map<String, dynamic> buildManifest({
  required ArCapabilities device,
  required ArRecordingResult recording,
  required DateTime startedAt,
  required Map<String, dynamic> coverage,
  required Map<String, dynamic> quality,
  required String capturedBy,
  ScaleReference? scaleReference,
  String notes = '',
}) {
  return {
    'format': 'sdt-capture',
    'version': 1,
    'platform': device.platform,
    'app_version': appVersion,
    'device': {
      'model': device.model,
      'os': device.os,
      'has_lidar': device.hasLidar,
      'has_depth_api': device.hasDepthApi,
    },
    'started_at': isoUtc(startedAt),
    'duration_s': roundTo(recording.durationS, 2),
    'video': {
      'file': recording.videoFile,
      'width': recording.width,
      'height': recording.height,
      'fps': roundTo(recording.fps, 2),
      'codec': recording.codec,
    },
    'pose_convention': 'opengl',
    'pose_layout': 'column_major_4x4',
    'world_up': '+y',
    'depth': recording.hasDepth
        ? {
            'available': true,
            'width': recording.depthWidth,
            'height': recording.depthHeight,
            'units': 'mm',
            'source': recording.depthSource,
            'every_nth_frame': recording.depthEveryNth,
          }
        : {'available': false, if (recording.depthDisabledReason != null) 'reason': recording.depthDisabledReason},
    'scale_reference': scaleReference?.toJson(),
    'coverage': coverage,
    'quality': {...quality, 'frames': recording.frames, 'dropped_frames': recording.dropped},
    'consent': {'owner_consent': true, 'captured_by': capturedBy, 'notes': notes},
  };
}

class BundleException implements Exception {
  const BundleException(this.message);

  final String message;

  @override
  String toString() => message;
}

/// Packs `depth/` into `depth.zip` (stored), writes `manifest.json` and lists the files to upload.
/// Safe to call again after a crash: an existing depth.zip is reused when `depth/` is gone.
Future<CaptureBundle> packageArCapture({
  required String directory,
  required Map<String, dynamic> manifest,
  void Function(double progress)? onProgress,
}) async {
  final video = File(joinPath(directory, manifest['video']?['file'] as String? ?? 'video.mp4'));
  final frames = File(joinPath(directory, 'frames.jsonl'));
  if (!await video.exists() || await video.length() == 0) throw const BundleException('The video file is missing.');
  if (!await frames.exists() || await frames.length() == 0) throw const BundleException('The pose file is missing.');

  final depthDir = Directory(joinPath(directory, 'depth'));
  final depthZip = File(joinPath(directory, 'depth.zip'));
  if (await depthDir.exists()) {
    final pngs = await depthDir
        .list()
        .where((e) => e is File && e.path.toLowerCase().endsWith('.png'))
        .map((e) => e.path)
        .toList();
    pngs.sort();
    if (pngs.isNotEmpty) {
      final entries = [for (final p in pngs) ZipEntrySource('depth/${p.split(RegExp(r'[\\/]')).last}', p)];
      final port = ReceivePort();
      final sub = port.listen((m) {
        if (m is double) onProgress?.call(m);
      });
      try {
        await _zipInIsolate(depthZip.path, entries, port.sendPort);
      } on ZipTooLargeException catch (e) {
        throw BundleException('Depth data is too large to package ($e). Record shorter walkthroughs.');
      } finally {
        await sub.cancel();
        port.close();
      }
    }
    await depthDir.delete(recursive: true);
  }

  final manifestFile = File(joinPath(directory, 'manifest.json'));
  await manifestFile.writeAsString(const JsonEncoder.withIndent('  ').convert(manifest), flush: true);

  final files = <BundleFile>[
    BundleFile(name: video.uri.pathSegments.last, path: video.path, size: await video.length()),
    BundleFile(name: 'frames.jsonl', path: frames.path, size: await frames.length()),
    if (await depthZip.exists()) BundleFile(name: 'depth.zip', path: depthZip.path, size: await depthZip.length()),
    BundleFile(name: 'manifest.json', path: manifestFile.path, size: await manifestFile.length()),
  ];
  return CaptureBundle(
    directory: directory,
    kind: 'phone_capture',
    files: files,
    manifest: manifest,
    scaleReference: manifest['scale_reference'] as Map<String, dynamic>?,
  );
}

/// Runs the ZIP writer on another isolate. Kept separate so the closure captures only sendable values.
Future<int> _zipInIsolate(String out, List<ZipEntrySource> entries, SendPort progress) =>
    Isolate.run(() => writeStoredZip(out, entries, onProgress: (done, total) {
          if (done % 50 == 0 || done == total) progress.send(done / total);
        }));

/// A plain video (DT-FR-04): only `video.mp4` / `video.mov`; scale comes from an ArUco marker or the review step.
/// Idempotent: when the source was already moved into [directory], that copy is used.
Future<CaptureBundle> packagePlainVideo({
  required String directory,
  required String videoPath,
  Map<String, dynamic>? scaleReference,
}) async {
  var src = File(videoPath);
  if (!await src.exists()) {
    for (final ext in const ['mp4', 'mov']) {
      final f = File(joinPath(directory, 'video.$ext'));
      if (await f.exists()) {
        src = f;
        break;
      }
    }
  }
  if (!await src.exists() || await src.length() == 0) throw const BundleException('The video file is missing.');
  final ext = src.path.toLowerCase().endsWith('.mov') ? 'mov' : 'mp4';
  final target = File(joinPath(directory, 'video.$ext'));
  if (src.absolute.path != target.absolute.path) {
    try {
      await src.rename(target.path);
    } on FileSystemException {
      await src.copy(target.path); // different volume (camera cache → app storage)
      await src.delete();
    }
  }
  return CaptureBundle(
    directory: directory,
    kind: 'video_upload',
    files: [BundleFile(name: 'video.$ext', path: target.path, size: await target.length())],
    scaleReference: scaleReference,
  );
}
