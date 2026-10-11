import '../capture/bundle.dart';

enum UploadStatus {
  /// Waiting for its turn (or for a retry back-off).
  pending,
  hashing,
  creating,
  uploading,
  completing,

  /// Wi-Fi only is on and the phone is on mobile data / offline.
  waitingNetwork,

  /// The token expired; resumes after signing in again.
  waitingAuth,
  paused,
  done,
  failed,
}

class UploadFile {
  UploadFile({required this.name, required this.path, required this.size, this.sha256, this.received = 0});

  factory UploadFile.fromJson(Map<String, dynamic> j) => UploadFile(
        name: j['name'] as String,
        path: j['path'] as String,
        size: (j['size'] as num).toInt(),
        sha256: j['sha256'] as String?,
        received: (j['received'] as num?)?.toInt() ?? 0,
      );

  final String name;
  final String path;
  final int size;
  String? sha256;
  int received;

  Map<String, dynamic> toJson() => {'name': name, 'path': path, 'size': size, 'sha256': sha256, 'received': received};
}

/// One capture in the persistent upload queue.
class UploadTask {
  UploadTask({
    required this.id,
    required this.spaceId,
    required this.spaceName,
    required this.kind,
    required this.directory,
    required this.files,
    required this.createdAt,
    this.manifest,
    this.scaleReference,
    this.scanId,
    this.status = UploadStatus.pending,
    this.error,
    this.attempts = 0,
    this.nextAttemptAt,
    this.checksumFailures = 0,
    this.allowMobileData = false,
    this.chunkSize,
    this.serverStatus,
    this.serverStage,
    this.serverProgress = 0,
    this.serverError,
    this.finishedAt,
    this.localDeleted = false,
  });

  factory UploadTask.fromBundle({
    required String id,
    required String spaceId,
    required String spaceName,
    required CaptureBundle bundle,
  }) =>
      UploadTask(
        id: id,
        spaceId: spaceId,
        spaceName: spaceName,
        kind: bundle.kind,
        directory: bundle.directory,
        files: [for (final f in bundle.files) UploadFile(name: f.name, path: f.path, size: f.size)],
        manifest: bundle.manifest,
        scaleReference: bundle.scaleReference,
        createdAt: DateTime.now(),
      );

  factory UploadTask.fromJson(Map<String, dynamic> j) => UploadTask(
        id: j['id'] as String,
        spaceId: j['space_id'] as String,
        spaceName: j['space_name'] as String? ?? '',
        kind: j['kind'] as String,
        directory: j['directory'] as String,
        files: [for (final f in j['files'] as List) UploadFile.fromJson((f as Map).cast<String, dynamic>())],
        createdAt: DateTime.tryParse(j['created_at'] as String? ?? '') ?? DateTime.now(),
        manifest: (j['manifest'] as Map?)?.cast<String, dynamic>(),
        scaleReference: (j['scale_reference'] as Map?)?.cast<String, dynamic>(),
        scanId: j['scan_id'] as String?,
        status: UploadStatus.values.asNameMap()[j['status']] ?? UploadStatus.pending,
        error: j['error'] as String?,
        attempts: (j['attempts'] as num?)?.toInt() ?? 0,
        nextAttemptAt: DateTime.tryParse(j['next_attempt_at'] as String? ?? ''),
        checksumFailures: (j['checksum_failures'] as num?)?.toInt() ?? 0,
        allowMobileData: j['allow_mobile_data'] as bool? ?? false,
        chunkSize: (j['chunk_size'] as num?)?.toInt(),
        serverStatus: j['server_status'] as String?,
        serverStage: j['server_stage'] as String?,
        serverProgress: (j['server_progress'] as num?)?.toDouble() ?? 0,
        serverError: j['server_error'] as String?,
        finishedAt: DateTime.tryParse(j['finished_at'] as String? ?? ''),
        localDeleted: j['local_deleted'] as bool? ?? false,
      );

  final String id;
  final String spaceId;
  final String spaceName;
  final String kind;
  final String directory;
  final List<UploadFile> files;
  final DateTime createdAt;
  final Map<String, dynamic>? manifest;
  final Map<String, dynamic>? scaleReference;
  String? scanId;
  UploadStatus status;
  String? error;
  int attempts;
  DateTime? nextAttemptAt;
  int checksumFailures;
  bool allowMobileData;
  int? chunkSize;
  String? serverStatus;
  String? serverStage;
  double serverProgress;
  String? serverError;
  DateTime? finishedAt;
  bool localDeleted;

  int get totalBytes => files.fold(0, (s, f) => s + f.size);
  int get sentBytes => files.fold(0, (s, f) => s + f.received.clamp(0, f.size));
  double get progress => totalBytes == 0 ? 0 : sentBytes / totalBytes;

  /// Statuses the queue may pick up.
  bool get isRunnable =>
      status == UploadStatus.pending ||
      status == UploadStatus.hashing ||
      status == UploadStatus.creating ||
      status == UploadStatus.uploading ||
      status == UploadStatus.completing ||
      status == UploadStatus.waitingNetwork;

  bool get isFinished => status == UploadStatus.done || status == UploadStatus.failed;

  Map<String, dynamic> toJson() => {
        'id': id,
        'space_id': spaceId,
        'space_name': spaceName,
        'kind': kind,
        'directory': directory,
        'files': [for (final f in files) f.toJson()],
        'created_at': createdAt.toIso8601String(),
        'manifest': manifest,
        'scale_reference': scaleReference,
        'scan_id': scanId,
        'status': status.name,
        'error': error,
        'attempts': attempts,
        'next_attempt_at': nextAttemptAt?.toIso8601String(),
        'checksum_failures': checksumFailures,
        'allow_mobile_data': allowMobileData,
        'chunk_size': chunkSize,
        'server_status': serverStatus,
        'server_stage': serverStage,
        'server_progress': serverProgress,
        'server_error': serverError,
        'finished_at': finishedAt?.toIso8601String(),
        'local_deleted': localDeleted,
      };
}
