// End-to-end check against a running backend (skipped unless SDT_IT_SERVER is set):
//
//   SDT_IT_SERVER=http://127.0.0.1:8000 SDT_IT_CAPTURE=/path/to/raw/capture flutter test test/server_integration_test.dart
//
// SDT_IT_CAPTURE is a directory as the native recorder leaves it (video.mp4, frames.jsonl, depth/*.png) plus
// manifest_input.json describing the recording — e.g. made by backend/app/pipeline/synthetic.py.
import 'dart:convert';
import 'dart:io';

import 'package:capture_app/src/api/api_client.dart';
import 'package:capture_app/src/capture/bundle.dart';
import 'package:capture_app/src/upload/upload_queue.dart';
import 'package:capture_app/src/upload/upload_task.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sdt_ar_capture/sdt_ar_capture.dart';

void main() {
  final env = Platform.environment;
  final server = env['SDT_IT_SERVER'];
  final capture = env['SDT_IT_CAPTURE'];

  test('package → resumable upload → server processing reaches review', () async {
    final api = ApiClient(timeout: const Duration(minutes: 2))..baseUrl = normalizeServerUrl(server!);
    final login = await api.login(env['SDT_IT_EMAIL'] ?? 'planner@demo.local', env['SDT_IT_PASSWORD'] ?? 'demo12345');
    api.token = login.token;
    final space = (await api.spaces()).firstWhere((s) => s.type == 'cafe');

    final input = jsonDecode(File('$capture/manifest_input.json').readAsStringSync()) as Map<String, dynamic>;
    final video = input['video'] as Map<String, dynamic>;
    final depth = input['depth'] as Map<String, dynamic>;
    final frames = File('$capture/frames.jsonl').readAsLinesSync().where((l) => l.trim().isNotEmpty).length;
    final depthFiles = Directory('$capture/depth').existsSync()
        ? Directory('$capture/depth').listSync().where((e) => !e.path.endsWith('_conf.png')).length
        : 0;
    final manifest = buildManifest(
      device: ArCapabilities(
          platform: input['platform'] as String,
          arSupported: true,
          hasLidar: depthFiles > 0,
          hasDepthApi: depthFiles > 0,
          model: 'integration-test',
          os: Platform.operatingSystem),
      recording: ArRecordingResult(
        directory: capture!,
        videoFile: 'video.mp4',
        frames: frames,
        depthFrames: depthFiles,
        durationS: (input['duration_s'] as num).toDouble(),
        width: video['width'] as int,
        height: video['height'] as int,
        fps: (video['fps'] as num).toDouble(),
        codec: video['codec'] as String,
        depthSource: depthFiles > 0 ? depth['source'] as String : null,
        depthWidth: depth['width'] as int?,
        depthHeight: depth['height'] as int?,
        depthEveryNth: depth['every_nth_frame'] as int? ?? 3,
      ),
      startedAt: DateTime.now(),
      coverage: const {'covered_m2': 30.0, 'explored_extent_m2': 36.0, 'coverage_ratio': 0.83, 'loops': 2},
      quality: const {'avg_speed_mps': 0.4, 'fast_motion_events': 0, 'tracking_limited_s': 0.0},
      capturedBy: login.user.id,
    );
    final bundle = await packageArCapture(directory: capture, manifest: manifest);
    expect(bundle.files.map((f) => f.name), containsAll(['video.mp4', 'frames.jsonl', 'manifest.json']));

    final store = Directory.systemTemp.createTempSync('sdt-it-');
    final queue = UploadQueue(
      api: api,
      storeFile: File('${store.path}/uploads.json'),
      network: () async => NetworkKind.wifi,
      deleteAfterUpload: () => false,
      minChunk: 64 * 1024,
    );
    final task = UploadTask.fromBundle(id: 'it', spaceId: space.id, spaceName: space.name, bundle: bundle);
    await queue.add(task);
    await queue.drain();
    expect(task.status, UploadStatus.done, reason: task.error);
    stdout.writeln('uploaded ${task.totalBytes} bytes as scan ${task.scanId} (server: ${task.serverStatus})');

    var status = task.serverStatus;
    final deadline = DateTime.now().add(const Duration(minutes: 8));
    while (DateTime.now().isBefore(deadline)) {
      final s = await api.scan(task.scanId!);
      status = s.status;
      if (s.isFinal) {
        stdout.writeln('server finished: ${s.status} ${s.error ?? ''}');
        break;
      }
      await Future<void>.delayed(const Duration(seconds: 3));
    }
    expect(status, 'review');
    queue.dispose();
    store.deleteSync(recursive: true);
  }, skip: server == null || capture == null ? 'set SDT_IT_SERVER and SDT_IT_CAPTURE to run' : false,
      timeout: const Timeout(Duration(minutes: 10)));
}
