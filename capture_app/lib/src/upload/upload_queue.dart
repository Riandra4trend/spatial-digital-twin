import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:isolate';
import 'dart:math' as math;

import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';

import '../api/api_client.dart';
import '../api/models.dart';
import 'upload_task.dart';

enum NetworkKind { none, wifi, mobile }

typedef NetworkProbe = Future<NetworkKind> Function();

/// SHA-256 of a file, streamed on another isolate (videos are often > 1 GB).
Future<String> sha256OfFile(String path) =>
    Isolate.run(() async => (await sha256.bind(File(path).openRead()).first).toString());

/// Persistent, resumable upload queue (docs/CAPTURE_BUNDLE.md §4).
///
/// * survives app restarts (tasks are stored in [storeFile]; interrupted tasks resume from the server's offsets);
/// * one upload at a time, oldest first; chunked PUTs with offset reconciliation (409 `offset_mismatch`);
/// * transient failures (offline, timeouts, 5xx, 429) back off exponentially (2 s … 5 min, with jitter);
/// * 401 pauses everything until the user signs in again; permanent errors (403/422/…) fail with the server's
///   message and can be retried by the user;
/// * honours "Wi-Fi only" unless the user allowed mobile data for a task.
class UploadQueue extends ChangeNotifier {
  UploadQueue({
    required this.api,
    required this.storeFile,
    required this.network,
    bool Function()? wifiOnly,
    bool Function()? deleteAfterUpload,
    Future<String> Function(String path)? hasher,
    DateTime Function()? clock,
    this.minChunk = 256 * 1024,
    this.defaultChunk = 8 * 1024 * 1024,
  })  : wifiOnly = wifiOnly ?? (() => false),
        deleteAfterUpload = deleteAfterUpload ?? (() => true),
        hasher = hasher ?? sha256OfFile,
        clock = clock ?? DateTime.now;

  final ApiClient api;
  final File storeFile;
  final NetworkProbe network;
  final bool Function() wifiOnly;
  final bool Function() deleteAfterUpload;
  final Future<String> Function(String path) hasher;
  final DateTime Function() clock;
  final int minChunk;
  final int defaultChunk;

  final List<UploadTask> _tasks = <UploadTask>[];
  final math.Random _random = math.Random();
  bool _running = false;
  bool _again = false;
  bool _authBlocked = false;
  bool _disposed = false;
  Timer? _timer;
  DateTime _lastNotify = DateTime.fromMillisecondsSinceEpoch(0);
  Future<void> _saving = Future<void>.value();

  List<UploadTask> get tasks => List.unmodifiable(_tasks);

  /// Tasks that still need work (not finished, not paused).
  int get activeCount => _tasks.where((t) => !t.isFinished && t.status != UploadStatus.paused).length;

  bool get authBlocked => _authBlocked;
  bool get isRunning => _running;

  UploadTask? byId(String id) => _tasks.where((t) => t.id == id).firstOrNull;

  Future<void> load() async {
    if (await storeFile.exists()) {
      try {
        final list = jsonDecode(await storeFile.readAsString()) as List;
        _tasks
          ..clear()
          ..addAll([for (final e in list) UploadTask.fromJson((e as Map).cast<String, dynamic>())]);
      } on Object catch (e) {
        debugPrint('upload store unreadable ($e); keeping a copy');
        await storeFile.rename('${storeFile.path}.corrupt-${clock().millisecondsSinceEpoch}');
      }
    }
    for (final t in _tasks) {
      // The app was killed mid-way: resume from the server's offsets.
      if (t.status == UploadStatus.hashing ||
          t.status == UploadStatus.creating ||
          t.status == UploadStatus.uploading ||
          t.status == UploadStatus.completing) {
        t.status = UploadStatus.pending;
      }
      if (t.status == UploadStatus.waitingAuth) t.status = UploadStatus.pending;
    }
    _notify(force: true);
  }

  Future<void> _save() {
    final snapshot = jsonEncode([for (final t in _tasks) t.toJson()]);
    _saving = _saving.then((_) async {
      try {
        await storeFile.parent.create(recursive: true);
        final tmp = File('${storeFile.path}.tmp');
        await tmp.writeAsString(snapshot, flush: true);
        await tmp.rename(storeFile.path);
      } on FileSystemException catch (e) {
        debugPrint('could not save the upload queue: $e');
      }
    });
    return _saving;
  }

  void _notify({bool force = false}) {
    if (_disposed) return;
    final now = DateTime.now();
    if (force || now.difference(_lastNotify) >= const Duration(milliseconds: 250)) {
      _lastNotify = now;
      notifyListeners();
    }
  }

  // ------------------------------------------------------------------ user actions

  Future<void> add(UploadTask task) async {
    _tasks.add(task);
    await _save();
    _notify(force: true);
    kick();
  }

  Future<void> pause(String id) async {
    final t = byId(id);
    if (t == null || t.isFinished) return;
    t.status = UploadStatus.paused;
    await _save();
    _notify(force: true);
  }

  Future<void> resume(String id) async {
    final t = byId(id);
    if (t == null || t.status != UploadStatus.paused) return;
    t
      ..status = UploadStatus.pending
      ..nextAttemptAt = null;
    await _save();
    _notify(force: true);
    kick();
  }

  /// Failed → try again from the server's offsets (or as a new scan if the old one is gone).
  Future<void> retry(String id) async {
    final t = byId(id);
    if (t == null || t.status == UploadStatus.done) return;
    t
      ..status = UploadStatus.pending
      ..attempts = 0
      ..checksumFailures = 0
      ..nextAttemptAt = null
      ..error = null;
    await _save();
    _notify(force: true);
    kick();
  }

  /// Upload this task on mobile data even when "Wi-Fi only" is on.
  Future<void> allowMobileData(String id) async {
    final t = byId(id);
    if (t == null) return;
    t.allowMobileData = true;
    if (t.status == UploadStatus.waitingNetwork) t.status = UploadStatus.pending;
    await _save();
    _notify(force: true);
    kick();
  }

  /// Removes the task, deletes its local files and cancels an unfinished scan on the server (best effort).
  Future<void> remove(String id, {bool deleteFiles = true}) async {
    final t = byId(id);
    if (t == null) return;
    _tasks.remove(t);
    await _save();
    _notify(force: true);
    if (t.scanId != null && t.status != UploadStatus.done) {
      try {
        await api.cancelScan(t.scanId!);
      } on ApiException {
        // offline or already gone: the server purges abandoned uploads
      }
    }
    if (deleteFiles) await _deleteLocal(t);
  }

  /// Removes finished tasks from the list (their local files are already gone or are deleted now).
  Future<void> clearFinished() async {
    final done = _tasks.where((t) => t.status == UploadStatus.done).toList();
    for (final t in done) {
      _tasks.remove(t);
      await _deleteLocal(t);
    }
    await _save();
    _notify(force: true);
  }

  void onSignedIn() {
    _authBlocked = false;
    for (final t in _tasks) {
      if (t.status == UploadStatus.waitingAuth) t.status = UploadStatus.pending;
    }
    _notify(force: true);
    kick();
  }

  void onSignedOut() {
    _authBlocked = true;
    _notify(force: true);
  }

  /// Refreshes the server-side processing state of uploaded scans (shown on the uploads screen).
  Future<void> refreshServerStatus() async {
    final cutoff = clock().subtract(const Duration(days: 7));
    for (final t in _tasks) {
      if (t.status != UploadStatus.done || t.scanId == null) continue;
      if (t.serverStatus == 'review' || t.serverStatus == 'failed' || t.serverStatus == 'cancelled') continue;
      if (t.finishedAt != null && t.finishedAt!.isBefore(cutoff)) continue;
      try {
        final s = await api.scan(t.scanId!);
        t
          ..serverStatus = s.status
          ..serverStage = s.stage
          ..serverProgress = s.progress
          ..serverError = s.error;
      } on ApiException catch (e) {
        if (e.isNetwork) break;
        if (e.status == 404) t.serverStatus = 'deleted';
      }
    }
    await _save();
    _notify(force: true);
  }

  // ------------------------------------------------------------------ the loop

  void kick() {
    if (_disposed) return;
    if (_running) {
      _again = true;
      return;
    }
    unawaited(_run());
  }

  /// Runs the queue until nothing is runnable right now and returns (tests, pull-to-refresh).
  Future<void> drain() async {
    if (_running) {
      _again = true;
      while (_running) {
        await Future<void>.delayed(const Duration(milliseconds: 5));
      }
      return;
    }
    await _run();
  }

  Future<void> _run() async {
    _running = true;
    _timer?.cancel();
    try {
      do {
        _again = false;
        while (!_disposed && !_authBlocked) {
          final net = await network();
          final t = _pick(net);
          if (t == null) break;
          await _process(t);
        }
      } while (_again && !_disposed);
    } finally {
      _running = false;
      _schedule();
    }
  }

  /// Oldest runnable task allowed on [net]; marks blocked ones as waiting for the network.
  UploadTask? _pick(NetworkKind net) {
    final now = clock();
    UploadTask? chosen;
    var changed = false;
    for (final t in _tasks) {
      if (!t.isRunnable) continue;
      final allowed = net == NetworkKind.wifi || (net == NetworkKind.mobile && (!wifiOnly() || t.allowMobileData));
      if (!allowed) {
        if (t.status != UploadStatus.waitingNetwork) {
          t.status = UploadStatus.waitingNetwork;
          changed = true;
        }
        continue;
      }
      if (t.status == UploadStatus.waitingNetwork) {
        t.status = UploadStatus.pending;
        changed = true;
      }
      if (t.nextAttemptAt != null && t.nextAttemptAt!.isAfter(now)) continue;
      chosen ??= t;
    }
    if (changed) _notify(force: true);
    return chosen;
  }

  void _schedule() {
    _timer?.cancel();
    if (_disposed || _authBlocked) return;
    final now = clock();
    Duration? wait;
    for (final t in _tasks) {
      if (!t.isRunnable) continue;
      final d = t.status == UploadStatus.waitingNetwork
          ? const Duration(seconds: 60) // connectivity changes also kick the queue
          : (t.nextAttemptAt == null ? Duration.zero : t.nextAttemptAt!.difference(now));
      if (wait == null || d < wait) wait = d;
    }
    if (wait == null) return;
    _timer = Timer(wait < const Duration(seconds: 1) ? const Duration(seconds: 1) : wait, kick);
  }

  bool _stillQueued(UploadTask t) => _tasks.contains(t) && t.status != UploadStatus.paused;

  void _set(UploadTask t, UploadStatus s) {
    if (t.status == UploadStatus.paused) return;
    t.status = s;
    _notify(force: true);
  }

  Future<void> _process(UploadTask t) async {
    try {
      for (final f in t.files) {
        final file = File(f.path);
        if (!await file.exists()) {
          _fail(t, 'The capture files are missing on this phone (${f.name}).');
          return;
        }
        if (await file.length() != f.size) {
          _fail(t, '${f.name} changed on this phone after recording.');
          return;
        }
      }

      if (t.files.any((f) => f.sha256 == null)) {
        _set(t, UploadStatus.hashing);
        for (final f in t.files) {
          f.sha256 ??= await hasher(f.path);
        }
        await _save();
        if (!_stillQueued(t)) return;
      }

      if (t.scanId == null) {
        _set(t, UploadStatus.creating);
        final created = await api.createScan(
          spaceId: t.spaceId,
          kind: t.kind,
          files: [for (final f in t.files) DeclaredFile(name: f.name, size: f.size, sha256: f.sha256)],
          manifest: t.manifest,
          scaleReference: t.scaleReference,
        );
        t
          ..scanId = created.scan.id
          ..chunkSize = created.upload.chunkSize;
        _applyState(t, created.upload);
        await _save();
      } else {
        final state = await api.uploadState(t.scanId!);
        t.chunkSize = math.min(t.chunkSize ?? state.chunkSize, state.chunkSize);
        _applyState(t, state);
      }

      _set(t, UploadStatus.uploading);
      var chunk = math.max(minChunk, t.chunkSize ?? defaultChunk);
      var sinceSave = 0;
      for (final f in t.files) {
        RandomAccessFile? raf;
        try {
          while (f.received < f.size) {
            if (!_stillQueued(t)) return;
            final net = await network();
            if (net == NetworkKind.none || (net == NetworkKind.mobile && wifiOnly() && !t.allowMobileData)) {
              t.status = UploadStatus.waitingNetwork;
              return;
            }
            raf ??= await File(f.path).open();
            final len = math.min(chunk, f.size - f.received);
            await raf.setPosition(f.received);
            final bytes = await raf.read(len);
            if (bytes.length != len) throw FileSystemException('unexpected end of file', f.path);
            try {
              final r = await api.putChunk(t.scanId!, f.name, f.received, bytes);
              f.received = r.received;
            } on ApiException catch (e) {
              if (e.code == 'offset_mismatch') {
                final received = receivedFromError(e);
                if (received == null) rethrow;
                f.received = received; // the server is the source of truth: resume there
                continue;
              }
              if (e.status == 413 && e.code == 'chunk_too_large' && chunk > minChunk) {
                chunk = math.max(minChunk, chunk ~/ 2);
                t.chunkSize = chunk;
                continue;
              }
              rethrow;
            }
            t
              ..attempts = 0
              ..error = null;
            _notify();
            if (++sinceSave >= 4) {
              sinceSave = 0;
              await _save();
            }
          }
        } finally {
          await raf?.close();
        }
      }
      await _save();

      if (!_stillQueued(t)) return;
      _set(t, UploadStatus.completing);
      try {
        _done(t, await api.completeScan(t.scanId!));
      } on ApiException catch (e) {
        if (e.code == 'incomplete' || e.code == 'checksum_mismatch') {
          if (e.code == 'checksum_mismatch') t.checksumFailures++;
          if (t.checksumFailures >= 3) {
            _fail(t, 'The upload was corrupted three times in transit; try again on another network.');
            return;
          }
          t.attempts++;
          if (t.attempts > 5) {
            _fail(t, 'The server keeps reporting incomplete files: ${e.message}');
            return;
          }
          _applyState(t, await api.uploadState(t.scanId!)); // the server dropped the bad bytes: send them again
          t.status = UploadStatus.pending;
          return;
        }
        rethrow;
      }
    } on ApiException catch (e) {
      await _handleApiError(t, e);
    } on FileSystemException catch (e) {
      _fail(t, 'Cannot read the capture files: ${e.message}');
    } finally {
      await _save();
      _notify(force: true);
    }
  }

  void _applyState(UploadTask t, UploadSession s) {
    for (final f in t.files) {
      f.received = s.receivedOf(f.name).clamp(0, f.size);
    }
  }

  Future<void> _handleApiError(UploadTask t, ApiException e) async {
    if (e.isUnauthorized) {
      t
        ..status = UploadStatus.waitingAuth
        ..error = 'Sign in again to continue uploading';
      _authBlocked = true;
      return;
    }
    if (e.isTransient) {
      _backoff(t, e.message);
      return;
    }
    if (e.code == 'not_uploading' && t.scanId != null) {
      // Usually our /complete call succeeded but the response was lost.
      try {
        final s = await api.scan(t.scanId!);
        if (s.uploadAccepted) {
          _done(t, s);
        } else {
          _fail(t, 'The server ${s.status == 'cancelled' ? 'cancelled' : 'rejected'} this scan'
              '${s.error != null ? ': ${s.error}' : '.'}');
        }
      } on ApiException catch (e2) {
        e2.isTransient ? _backoff(t, e2.message) : _fail(t, e2.message);
      }
      return;
    }
    if (e.status == 404 && t.scanId != null) {
      t.scanId = null;
      for (final f in t.files) {
        f.received = 0;
      }
      _fail(t, 'The scan no longer exists on the server. Retry to upload it as a new scan.');
      return;
    }
    if (e.status == 404) {
      _fail(t, 'The space no longer exists or you no longer have access to it.');
      return;
    }
    _fail(t, e.message);
  }

  void _backoff(UploadTask t, String message) {
    t.attempts++;
    final secs = math.min(300, 1 << math.min(t.attempts, 9));
    final jitterMs = (_random.nextDouble() * 0.25 * secs * 1000).round();
    t
      ..status = UploadStatus.pending
      ..error = message
      ..nextAttemptAt = clock().add(Duration(seconds: secs, milliseconds: jitterMs));
  }

  void _done(UploadTask t, ScanInfo s) {
    t
      ..status = UploadStatus.done
      ..error = null
      ..nextAttemptAt = null
      ..finishedAt = clock()
      ..serverStatus = s.status
      ..serverStage = s.stage
      ..serverProgress = s.progress
      ..serverError = s.error;
    for (final f in t.files) {
      f.received = f.size;
    }
    if (deleteAfterUpload()) unawaited(_deleteLocal(t));
  }

  void _fail(UploadTask t, String message) {
    t
      ..status = UploadStatus.failed
      ..error = message
      ..nextAttemptAt = null;
  }

  Future<void> _deleteLocal(UploadTask t) async {
    if (t.localDeleted) return;
    try {
      final d = Directory(t.directory);
      if (await d.exists()) await d.delete(recursive: true);
      t.localDeleted = true;
    } on FileSystemException catch (e) {
      debugPrint('could not delete ${t.directory}: $e');
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _timer?.cancel();
    super.dispose();
  }
}
