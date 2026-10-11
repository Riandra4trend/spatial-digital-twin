import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:capture_app/src/api/api_client.dart';
import 'package:capture_app/src/upload/upload_queue.dart';
import 'package:capture_app/src/upload/upload_task.dart';
import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

class FakeFile {
  FakeFile(this.size, this.sha256);

  final int size;
  final String? sha256;
  final BytesBuilder data = BytesBuilder();
}

class FakeScan {
  FakeScan(this.id, this.files);

  final String id;
  final Map<String, FakeFile> files;
  String status = 'uploading';
}

/// In-memory implementation of the upload protocol (docs/CAPTURE_BUNDLE.md §4) with failure injection.
class FakeServer {
  FakeServer({this.chunkSize = 4096});

  int chunkSize;
  final Map<String, FakeScan> scans = {};
  final List<String> calls = [];

  /// One-shot faults: `(method path-prefix, action)`; action is an int status, `'drop'` (store, then lose the
  /// response), `'shrink'` (lower the chunk limit), `'corrupt'` (flip a stored byte before /complete) or
  /// `'complete_lost'` (complete, then lose the response).
  final List<(String, Object)> faults = [];

  late final MockClient client = MockClient(_handle);

  http.Response _json(int status, Object body) =>
      http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json'});

  Map<String, dynamic> _scanJson(FakeScan s) => {
        'id': s.id,
        'space_id': 's1',
        'twin_id': null,
        'kind': 'phone_capture',
        'status': s.status,
        'stage': s.status == 'queued' ? 'queued' : null,
        'progress': 0.0,
        'quality': <String, dynamic>{},
        'error': null,
      };

  Map<String, dynamic> _state(FakeScan s) => {
        'chunk_size': chunkSize,
        'files': [
          for (final e in s.files.entries) {'name': e.key, 'size': e.value.size, 'received': e.value.data.length}
        ],
      };

  Future<http.Response> _handle(http.Request req) async {
    final path = req.url.path;
    final key = '${req.method} $path';
    calls.add(key);
    Object? fault;
    final i = faults.indexWhere((f) => key.startsWith(f.$1));
    if (i >= 0) fault = faults.removeAt(i).$2;
    if (fault is int) return _json(fault, {'detail': 'injected $fault'});

    final m = RegExp(r'^/api/v1/scans/([^/]+)(/.*)?$').firstMatch(path);
    if (req.method == 'POST' && RegExp(r'^/api/v1/spaces/[^/]+/scans$').hasMatch(path)) {
      final body = jsonDecode(req.body) as Map<String, dynamic>;
      if (body['owner_consent'] != true) return _json(422, {'detail': {'message': 'consent required'}});
      final id = 'scan-${scans.length + 1}';
      final scan = FakeScan(id, {
        for (final f in body['files'] as List) f['name'] as String: FakeFile(f['size'] as int, f['sha256'] as String?)
      });
      scans[id] = scan;
      return _json(201, {'scan': _scanJson(scan), 'upload': _state(scan)});
    }
    if (m == null) return _json(404, {'detail': 'Not Found'});
    final scan = scans[m.group(1)];
    if (scan == null) return _json(404, {'detail': 'scan not found'});
    final rest = m.group(2) ?? '';
    if (req.method == 'GET' && rest == '/upload') return _json(200, _state(scan));
    if (req.method == 'GET' && rest.isEmpty) return _json(200, _scanJson(scan));
    if (req.method == 'POST' && rest == '/cancel') {
      scan.status = 'cancelled';
      return _json(200, _scanJson(scan));
    }
    if (req.method == 'PUT' && rest.startsWith('/files/')) {
      if (scan.status != 'uploading') {
        return _json(409, {'detail': {'code': 'not_uploading', 'message': 'scan is ${scan.status}'}});
      }
      final f = scan.files[Uri.decodeComponent(rest.substring(7))];
      if (f == null) return _json(404, {'detail': 'not declared'});
      if (fault == 'shrink') chunkSize = 1500; // the server's chunk limit was lowered mid-upload
      final offset = int.parse(req.url.queryParameters['offset']!);
      if (offset != f.data.length) {
        return _json(409, {
          'detail': {'code': 'offset_mismatch', 'message': 'expected ${f.data.length}', 'received': f.data.length}
        });
      }
      if (req.bodyBytes.length > chunkSize) {
        return _json(413, {'detail': {'code': 'chunk_too_large', 'message': 'max $chunkSize'}});
      }
      if (f.data.length + req.bodyBytes.length > f.size) {
        return _json(413, {'detail': {'code': 'too_large', 'message': 'beyond declared size'}});
      }
      f.data.add(req.bodyBytes);
      if (fault == 'drop') throw http.ClientException('connection reset');
      return _json(200, {'name': 'x', 'size': f.size, 'received': f.data.length, 'complete': f.data.length == f.size});
    }
    if (req.method == 'POST' && rest == '/complete') {
      if (scan.status != 'uploading') {
        return _json(409, {'detail': {'code': 'not_uploading', 'message': 'scan is ${scan.status}'}});
      }
      final missing = [for (final e in scan.files.entries) if (e.value.data.length != e.value.size) e.key];
      if (missing.isNotEmpty) {
        return _json(409, {'detail': {'code': 'incomplete', 'message': 'files are incomplete', 'files': missing}});
      }
      if (fault == 'corrupt') {
        final f = scan.files.values.first;
        final bytes = f.data.takeBytes()..[0] ^= 0xFF;
        f.data.add(bytes);
      }
      for (final e in scan.files.entries) {
        final f = e.value;
        final bytes = f.data.toBytes();
        if (f.sha256 != null && sha256.convert(bytes).toString() != f.sha256) {
          f.data.clear();
          return _json(422, {'detail': {'code': 'checksum_mismatch', 'message': '${e.key} does not match its SHA-256'}});
        }
      }
      scan.status = 'queued';
      if (fault == 'complete_lost') throw http.ClientException('timeout');
      return _json(200, _scanJson(scan));
    }
    return _json(405, {'detail': 'method not allowed'});
  }
}

class Clock {
  DateTime now = DateTime(2026, 10, 5, 12);

  void advance(Duration d) => now = now.add(d);
}

void main() {
  late Directory tmp;
  late FakeServer server;
  late ApiClient api;
  late Clock clock;
  var network = NetworkKind.wifi;
  var wifiOnly = false;
  final payload = <String, Uint8List>{};

  setUp(() {
    tmp = Directory.systemTemp.createTempSync('sdt-queue-');
    server = FakeServer();
    api = ApiClient(client: server.client)
      ..baseUrl = 'https://twin.test'
      ..token = 't';
    clock = Clock();
    network = NetworkKind.wifi;
    wifiOnly = false;
    payload.clear();
  });
  tearDown(() {
    if (tmp.existsSync()) tmp.deleteSync(recursive: true);
  });

  UploadQueue makeQueue({bool delete = true}) => UploadQueue(
        api: api,
        storeFile: File('${tmp.path}/uploads.json'),
        network: () async => network,
        wifiOnly: () => wifiOnly,
        deleteAfterUpload: () => delete,
        clock: () => clock.now,
        minChunk: 512,
      );

  UploadTask makeTask({int videoBytes = 10000}) {
    final dir = Directory('${tmp.path}/cap')..createSync(recursive: true);
    final sizes = {'video.mp4': videoBytes, 'frames.jsonl': 3000, 'manifest.json': 1};
    final files = <UploadFile>[];
    for (final e in sizes.entries) {
      final bytes = Uint8List.fromList(List.generate(e.value, (i) => (i * 31 + e.key.length) % 256));
      payload[e.key] = bytes;
      final f = File('${dir.path}/${e.key}')..writeAsBytesSync(bytes);
      files.add(UploadFile(name: e.key, path: f.path, size: e.value));
    }
    return UploadTask(
      id: 'task-1',
      spaceId: 's1',
      spaceName: 'Kopi Senja',
      kind: 'phone_capture',
      directory: dir.path,
      files: files,
      createdAt: clock.now,
      manifest: const {'format': 'sdt-capture', 'version': 1},
    );
  }

  void expectServerHasPayload() {
    final scan = server.scans.values.single;
    for (final e in payload.entries) {
      expect(scan.files[e.key]!.data.toBytes(), e.value, reason: e.key);
    }
  }

  test('uploads every file in chunks, completes and deletes the local copy', () async {
    final q = makeQueue();
    final t = makeTask();
    await q.add(t);
    await q.drain();
    expect(t.status, UploadStatus.done, reason: t.error);
    expect(t.scanId, 'scan-1');
    expect(t.serverStatus, 'queued');
    expectServerHasPayload();
    expect(server.calls.where((c) => c.startsWith('PUT')).length, 3 + 1 + 1); // 10000 B in 4096 B chunks + 2 files
    expect(Directory(t.directory).existsSync(), isFalse);
    expect(t.files.every((f) => f.sha256 != null), isTrue);
    q.dispose();
  });

  test('a lost response is reconciled from the server offset (409 offset_mismatch)', () async {
    final q = makeQueue();
    final t = makeTask();
    server.faults.add(('PUT /api/v1/scans/scan-1/files/video.mp4', 'drop'));
    await q.add(t);
    await q.drain();
    expect(t.status, UploadStatus.pending); // transient: backing off
    expect(t.nextAttemptAt, isNotNull);
    expect(t.attempts, 1);
    clock.advance(const Duration(minutes: 1));
    await q.drain();
    expect(t.status, UploadStatus.done, reason: t.error);
    expectServerHasPayload();
    q.dispose();
  });

  test('server errors back off exponentially, then succeed', () async {
    final q = makeQueue();
    final t = makeTask();
    server.faults
      ..add(('POST /api/v1/spaces', 503))
      ..add(('POST /api/v1/spaces', 503));
    await q.add(t);
    await q.drain();
    expect(t.attempts, 1);
    final first = t.nextAttemptAt!.difference(clock.now);
    clock.advance(first + const Duration(seconds: 1));
    await q.drain();
    expect(t.attempts, 2);
    final second = t.nextAttemptAt!.difference(clock.now);
    expect(second, greaterThan(first));
    clock.advance(const Duration(minutes: 10));
    await q.drain();
    expect(t.status, UploadStatus.done, reason: t.error);
    q.dispose();
  });

  test('401 pauses the queue until the user signs in again', () async {
    final q = makeQueue();
    final t = makeTask();
    server.faults.add(('POST /api/v1/spaces', 401));
    await q.add(t);
    await q.drain();
    expect(t.status, UploadStatus.waitingAuth);
    expect(q.authBlocked, isTrue);
    q.onSignedIn();
    await q.drain();
    expect(t.status, UploadStatus.done, reason: t.error);
    q.dispose();
  });

  test('a rejected scan fails with the server message and can be retried', () async {
    final q = makeQueue();
    final t = makeTask();
    server.faults.add(('POST /api/v1/spaces', 422));
    await q.add(t);
    await q.drain();
    expect(t.status, UploadStatus.failed);
    expect(t.error, 'injected 422');
    await q.retry(t.id);
    await q.drain();
    expect(t.status, UploadStatus.done, reason: t.error);
    q.dispose();
  });

  test('413 chunk_too_large halves the chunk size until it fits', () async {
    final q = makeQueue();
    final t = makeTask();
    server.faults.add(('PUT /api/v1/scans/scan-1/files/video.mp4', 'shrink'));
    await q.add(t);
    await q.drain();
    expect(t.status, UploadStatus.done, reason: t.error);
    expect(t.chunkSize, 1024); // 4096 → 2048 → 1024
    expect(server.calls.where((c) => c.startsWith('PUT')).length, greaterThan(10));
    expectServerHasPayload();
    q.dispose();
  });

  test('checksum mismatch on /complete re-sends the dropped file', () async {
    final q = makeQueue();
    final t = makeTask();
    server.faults.add(('POST /api/v1/scans/scan-1/complete', 'corrupt'));
    await q.add(t);
    await q.drain();
    expect(t.status, UploadStatus.done, reason: t.error);
    expect(t.checksumFailures, 1);
    expectServerHasPayload();
    q.dispose();
  });

  test('a lost /complete response is recognised as done (409 not_uploading)', () async {
    final q = makeQueue();
    final t = makeTask();
    server.faults.add(('POST /api/v1/scans/scan-1/complete', 'complete_lost'));
    await q.add(t);
    await q.drain();
    expect(t.status, UploadStatus.pending);
    clock.advance(const Duration(minutes: 1));
    await q.drain();
    expect(t.status, UploadStatus.done, reason: t.error);
    expect(server.scans.length, 1); // no duplicate scan
    q.dispose();
  });

  test('Wi-Fi only waits on mobile data unless allowed for the task', () async {
    final q = makeQueue();
    final t = makeTask();
    network = NetworkKind.mobile;
    wifiOnly = true;
    await q.add(t);
    await q.drain();
    expect(t.status, UploadStatus.waitingNetwork);
    expect(server.calls, isEmpty);
    await q.allowMobileData(t.id);
    await q.drain();
    expect(t.status, UploadStatus.done, reason: t.error);
    q.dispose();
  });

  test('offline: nothing is sent; the task resumes when the network returns', () async {
    final q = makeQueue();
    final t = makeTask();
    network = NetworkKind.none;
    await q.add(t);
    await q.drain();
    expect(t.status, UploadStatus.waitingNetwork);
    network = NetworkKind.wifi;
    await q.drain();
    expect(t.status, UploadStatus.done, reason: t.error);
    q.dispose();
  });

  test('state survives an app restart mid-upload', () async {
    final q1 = makeQueue();
    final t = makeTask(videoBytes: 20000);
    // Stop after a few chunks: the server goes away.
    server.faults.add(('PUT /api/v1/scans/scan-1/files/video.mp4', 'drop'));
    await q1.add(t);
    await q1.drain();
    expect(t.status, UploadStatus.pending);
    q1.dispose();

    final q2 = makeQueue();
    await q2.load();
    final restored = q2.byId('task-1')!;
    expect(restored.scanId, 'scan-1');
    clock.advance(const Duration(minutes: 1));
    await q2.drain();
    expect(restored.status, UploadStatus.done, reason: restored.error);
    expectServerHasPayload();
    q2.dispose();
  });

  test('missing local files fail clearly; removing cancels the scan', () async {
    final q = makeQueue(delete: false);
    final t = makeTask();
    File(t.files.first.path).deleteSync();
    await q.add(t);
    await q.drain();
    expect(t.status, UploadStatus.failed);
    expect(t.error, contains('missing'));
    await q.remove(t.id);
    expect(q.tasks, isEmpty);
    expect(Directory(t.directory).existsSync(), isFalse);
    q.dispose();
  });

  test('a scan deleted on the server is re-created on retry', () async {
    final q = makeQueue();
    final t = makeTask();
    server.faults.add(('PUT /api/v1/scans/scan-1/files/video.mp4', 'drop'));
    await q.add(t);
    await q.drain();
    server.scans.clear(); // admin purged it
    clock.advance(const Duration(minutes: 1));
    await q.drain();
    expect(t.status, UploadStatus.failed);
    expect(t.scanId, isNull);
    await q.retry(t.id);
    await q.drain();
    expect(t.status, UploadStatus.done, reason: t.error);
    expect(t.scanId, 'scan-1'); // new id from the fresh fake server map
    q.dispose();
  });
}
