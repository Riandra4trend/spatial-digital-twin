import 'dart:convert';
import 'dart:io';

import 'package:path_provider/path_provider.dart';
import 'package:sdt_ar_capture/sdt_ar_capture.dart';

import '../util.dart';
import 'bundle.dart';

/// Metadata written next to a recording (`capture.json`) so that a capture survives an app crash between
/// "stop" and "upload" and can be recovered from the uploads screen.
class CaptureMeta {
  CaptureMeta({
    required this.directory,
    required this.spaceId,
    required this.spaceName,
    required this.kind,
    required this.startedAt,
    required this.capturedBy,
    this.scaleReference,
    this.notes = '',
    this.device,
    this.recording,
    this.coverage,
    this.quality,
    this.warnings = const [],
    this.videoPath,
  });

  factory CaptureMeta.fromJson(String directory, Map<String, dynamic> j) => CaptureMeta(
        directory: directory,
        spaceId: j['space_id'] as String,
        spaceName: j['space_name'] as String? ?? '',
        kind: j['kind'] as String? ?? 'phone_capture',
        startedAt: DateTime.tryParse(j['started_at'] as String? ?? '') ?? DateTime.now(),
        capturedBy: j['captured_by'] as String? ?? '',
        scaleReference: (j['scale_reference'] as Map?)?.cast<String, dynamic>(),
        notes: j['notes'] as String? ?? '',
        device: (j['device'] as Map?)?.cast<String, dynamic>(),
        recording: (j['recording'] as Map?)?.cast<String, dynamic>(),
        coverage: (j['coverage'] as Map?)?.cast<String, dynamic>(),
        quality: (j['quality'] as Map?)?.cast<String, dynamic>(),
        warnings: [for (final w in j['warnings'] as List? ?? const []) '$w'],
        videoPath: j['video_path'] as String?,
      );

  final String directory;
  final String spaceId;
  final String spaceName;

  /// `phone_capture` or `video_upload`.
  final String kind;
  final DateTime startedAt;
  final String capturedBy;
  Map<String, dynamic>? scaleReference;
  String notes;
  Map<String, dynamic>? device;

  /// Set once the recording was finalised (ArRecordingResult.toMap()).
  Map<String, dynamic>? recording;
  Map<String, dynamic>? coverage;
  Map<String, dynamic>? quality;
  List<String> warnings;

  /// Plain-video captures: where the camera plugin left the file.
  String? videoPath;

  bool get isFinalised => kind == 'video_upload' ? videoPath != null : recording != null;

  Map<String, dynamic> toJson() => {
        'space_id': spaceId,
        'space_name': spaceName,
        'kind': kind,
        'started_at': startedAt.toIso8601String(),
        'captured_by': capturedBy,
        'scale_reference': scaleReference,
        'notes': notes,
        'device': device,
        'recording': recording,
        'coverage': coverage,
        'quality': quality,
        'warnings': warnings,
        'video_path': videoPath,
      };

  ArCapabilities get capabilities => device == null ? ArCapabilities.unsupported : ArCapabilities.fromMap(device!);

  ArRecordingResult? get recordingResult => recording == null ? null : ArRecordingResult.fromMap(recording!);

  /// The manifest for an AR capture (null for plain videos or unfinished recordings).
  Map<String, dynamic>? buildManifestJson() {
    final rec = recordingResult;
    if (kind != 'phone_capture' || rec == null) return null;
    return buildManifest(
      device: capabilities,
      recording: rec,
      startedAt: startedAt,
      coverage: coverage ?? const {},
      quality: quality ?? const {},
      capturedBy: capturedBy,
      notes: notes,
    )..['scale_reference'] = scaleReference;
  }
}

/// Where recordings live: app-specific external storage on Android (never backed up, no permission needed),
/// Application Support on iOS (excluded from backups).
class CaptureStore {
  CaptureStore(this.root);

  final Directory root;

  static Future<CaptureStore> open() async {
    Directory base;
    if (Platform.isAndroid) {
      base = await getExternalStorageDirectory() ?? await getApplicationSupportDirectory();
    } else {
      base = await getApplicationSupportDirectory();
    }
    final root = Directory(joinPath(base.path, 'captures'));
    await root.create(recursive: true);
    if (Platform.isIOS) {
      try {
        await ArCapture.instance.excludeFromBackup(root.path);
      } on Object {
        // best effort
      }
    }
    return CaptureStore(root);
  }

  Future<Directory> newCaptureDirectory() async {
    final d = Directory(joinPath(root.path, newId()));
    await d.create(recursive: true);
    return d;
  }

  static File metaFile(String directory) => File(joinPath(directory, 'capture.json'));

  static Future<void> writeMeta(CaptureMeta meta) async {
    final f = metaFile(meta.directory);
    final tmp = File('${f.path}.tmp');
    await tmp.writeAsString(jsonEncode(meta.toJson()), flush: true);
    await tmp.rename(f.path);
  }

  static Future<CaptureMeta?> readMeta(String directory) async {
    final f = metaFile(directory);
    if (!await f.exists()) return null;
    try {
      return CaptureMeta.fromJson(directory, (jsonDecode(await f.readAsString()) as Map).cast<String, dynamic>());
    } on Object {
      return null;
    }
  }

  /// Capture directories that no upload task references. Finalised ones can be recovered; unfinished ones (the app
  /// died while recording — the MP4 has no index and cannot be decoded) are deleted after an hour.
  Future<List<CaptureMeta>> recoverable(Set<String> referencedDirectories) async {
    final out = <CaptureMeta>[];
    if (!await root.exists()) return out;
    final referenced = {for (final d in referencedDirectories) Directory(d).absolute.path};
    await for (final e in root.list()) {
      if (e is! Directory || referenced.contains(e.absolute.path)) continue;
      final meta = await readMeta(e.path);
      if (meta != null && meta.isFinalised) {
        out.add(meta);
        continue;
      }
      final age = DateTime.now().difference((await e.stat()).modified);
      if (age > const Duration(hours: 1)) {
        try {
          await e.delete(recursive: true);
        } on FileSystemException {
          // in use or already gone
        }
      }
    }
    out.sort((a, b) => b.startedAt.compareTo(a.startedAt));
    return out;
  }

  Future<int> usedBytes() async {
    var total = 0;
    if (!await root.exists()) return 0;
    await for (final e in root.list(recursive: true, followLinks: false)) {
      if (e is File) {
        try {
          total += await e.length();
        } on FileSystemException {
          // deleted while listing
        }
      }
    }
    return total;
  }

  static Future<void> discard(String directory) async {
    final d = Directory(directory);
    if (await d.exists()) await d.delete(recursive: true);
  }
}

/// Packages a finalised capture for the upload queue (AR or plain video).
Future<CaptureBundle> packageCapture(CaptureMeta meta, {void Function(double)? onProgress}) async {
  if (meta.kind == 'video_upload') {
    return packagePlainVideo(directory: meta.directory, videoPath: meta.videoPath!, scaleReference: meta.scaleReference);
  }
  final manifest = meta.buildManifestJson();
  if (manifest == null) throw const BundleException('The recording was not finished.');
  return packageArCapture(directory: meta.directory, manifest: manifest, onProgress: onProgress);
}
