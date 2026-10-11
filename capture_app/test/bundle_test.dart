import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:capture_app/src/api/api_client.dart';
import 'package:capture_app/src/capture/bundle.dart';
import 'package:capture_app/src/capture/scale_reference.dart';
import 'package:capture_app/src/capture/stored_zip.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sdt_ar_capture/sdt_ar_capture.dart';

/// Minimal ZIP reader: (name, data) for every central-directory entry, checking local headers and CRCs.
List<(String, Uint8List)> readZip(Uint8List z) {
  final bd = ByteData.sublistView(z);
  final eocd = z.length - 22;
  expect(bd.getUint32(eocd, Endian.little), 0x06054b50);
  final count = bd.getUint16(eocd + 10, Endian.little);
  var p = bd.getUint32(eocd + 16, Endian.little);
  final out = <(String, Uint8List)>[];
  for (var i = 0; i < count; i++) {
    expect(bd.getUint32(p, Endian.little), 0x02014b50);
    expect(bd.getUint16(p + 10, Endian.little), 0, reason: 'stored');
    final crc = bd.getUint32(p + 16, Endian.little);
    final size = bd.getUint32(p + 24, Endian.little);
    final nameLen = bd.getUint16(p + 28, Endian.little);
    final local = bd.getUint32(p + 42, Endian.little);
    final name = ascii.decode(z.sublist(p + 46, p + 46 + nameLen));
    expect(bd.getUint32(local, Endian.little), 0x04034b50);
    final localName = bd.getUint16(local + 26, Endian.little);
    final dataStart = local + 30 + localName + bd.getUint16(local + 28, Endian.little);
    final data = z.sublist(dataStart, dataStart + size);
    expect(Crc32.of(data), crc, reason: name);
    out.add((name, data));
    p += 46 + nameLen;
  }
  return out;
}

ArCapabilities caps() => const ArCapabilities(
    platform: 'ios', arSupported: true, hasLidar: true, hasDepthApi: true, model: 'iPhone15,3', os: 'iOS 19.1');

ArRecordingResult recording(String dir, {int depthFrames = 2}) => ArRecordingResult(
      directory: dir,
      videoFile: 'video.mp4',
      frames: 9000,
      depthFrames: depthFrames,
      durationS: 300.04,
      width: 1920,
      height: 1440,
      fps: 29.97,
      depthSource: depthFrames > 0 ? 'lidar' : null,
      depthWidth: 256,
      depthHeight: 192,
    );

void main() {
  late Directory tmp;
  setUp(() => tmp = Directory.systemTemp.createTempSync('sdt-bundle-'));
  tearDown(() => tmp.deleteSync(recursive: true));

  test('CRC-32 check value', () {
    expect(Crc32.of(ascii.encode('123456789')), 0xCBF43926);
    expect(Crc32.of(const []), 0);
  });

  test('stored ZIP round trip', () async {
    final files = <String, List<int>>{
      'depth/000000.png': List.generate(5000, (i) => i % 251),
      'depth/000000_conf.png': [0, 1, 2, 2, 1],
      'depth/000003.png': const [],
    };
    final entries = <ZipEntrySource>[];
    for (final e in files.entries) {
      final f = File('${tmp.path}/${e.key.split('/').last}')..writeAsBytesSync(e.value);
      entries.add(ZipEntrySource(e.key, f.path));
    }
    final out = '${tmp.path}/depth.zip';
    var progress = 0;
    final size = await writeStoredZip(out, entries, onProgress: (d, t) => progress = d);
    final bytes = File(out).readAsBytesSync();
    expect(size, bytes.length);
    expect(progress, 3);
    final read = readZip(bytes);
    expect(read.map((e) => e.$1), files.keys);
    for (final (name, data) in read) {
      expect(data, files[name]);
    }
  });

  test('unsafe entry names are rejected and leave no file behind', () async {
    final f = File('${tmp.path}/a.png')..writeAsBytesSync([1]);
    final out = '${tmp.path}/bad.zip';
    await expectLater(writeStoredZip(out, [ZipEntrySource('../a.png', f.path)]), throwsArgumentError);
    expect(File(out).existsSync(), isFalse);
  });

  test('manifest matches the capture-bundle contract (backend validate_manifest)', () {
    final m = buildManifest(
      device: caps(),
      recording: recording(tmp.path),
      startedAt: DateTime.utc(2026, 10, 4, 8, 12, 3),
      coverage: const {'covered_m2': 212.5, 'explored_extent_m2': 251.0, 'coverage_ratio': 0.85, 'loops': 2},
      quality: const {'avg_speed_mps': 0.42, 'fast_motion_events': 3, 'tracking_limited_s': 2.1},
      capturedBy: 'user-1',
      scaleReference: const DistanceReference(p1: [0, 0, 0], p2: [4.2, 0, 0], meters: 4.25, label: 'counter'),
    );
    for (final k in ['format', 'version', 'platform', 'video', 'pose_convention', 'pose_layout']) {
      expect(m.containsKey(k), isTrue, reason: k);
    }
    expect(m['format'], 'sdt-capture');
    expect(m['version'], 1);
    expect(m['pose_convention'], 'opengl');
    expect(m['pose_layout'], 'column_major_4x4');
    expect(m['world_up'], '+y');
    expect(m['started_at'], '2026-10-04T08:12:03Z');
    expect(m['video'], containsPair('file', 'video.mp4'));
    expect(m['depth'], containsPair('source', 'lidar'));
    expect(m['depth'], containsPair('every_nth_frame', 3));
    expect((m['scale_reference'] as Map)['type'], 'distance');
    expect((m['consent'] as Map)['owner_consent'], isTrue);
    expect(jsonDecode(jsonEncode(m)), m); // plain JSON

    final noDepth = buildManifest(
      device: caps(),
      recording: recording(tmp.path, depthFrames: 0),
      startedAt: DateTime.utc(2026),
      coverage: const {},
      quality: const {},
      capturedBy: 'u',
    );
    expect(noDepth['depth'], {'available': false});
    expect(noDepth['scale_reference'], isNull);
  });

  test('packaging an AR capture zips depth/, writes manifest.json and lists the files', () async {
    final dir = tmp.path;
    File('$dir/video.mp4').writeAsBytesSync(List.filled(1000, 7));
    File('$dir/frames.jsonl').writeAsStringSync('{"i":0}\n');
    Directory('$dir/depth').createSync();
    File('$dir/depth/000000.png').writeAsBytesSync([1, 2, 3]);
    File('$dir/depth/000003.png').writeAsBytesSync([4, 5]);
    final manifest = buildManifest(
        device: caps(), recording: recording(dir), startedAt: DateTime.now(), coverage: const {}, quality: const {}, capturedBy: 'u');
    final bundle = await packageArCapture(directory: dir, manifest: manifest);
    expect(bundle.kind, 'phone_capture');
    expect(bundle.files.map((f) => f.name), ['video.mp4', 'frames.jsonl', 'depth.zip', 'manifest.json']);
    expect(Directory('$dir/depth').existsSync(), isFalse);
    final entries = readZip(File('$dir/depth.zip').readAsBytesSync());
    expect(entries.map((e) => e.$1), ['depth/000000.png', 'depth/000003.png']);
    expect(jsonDecode(File('$dir/manifest.json').readAsStringSync())['format'], 'sdt-capture');
    for (final f in bundle.files) {
      expect(File(f.path).lengthSync(), f.size);
    }
    // Idempotent: packaging again (e.g. after a crash) reuses depth.zip.
    final again = await packageArCapture(directory: dir, manifest: manifest);
    expect(again.files.map((f) => f.name), contains('depth.zip'));
  });

  test('packaging fails clearly when the video is missing', () async {
    File('${tmp.path}/frames.jsonl').writeAsStringSync('{}\n');
    await expectLater(
        packageArCapture(
            directory: tmp.path,
            manifest: buildManifest(
                device: caps(),
                recording: recording(tmp.path),
                startedAt: DateTime.now(),
                coverage: const {},
                quality: const {},
                capturedBy: 'u')),
        throwsA(isA<BundleException>()));
  });

  test('plain video packaging moves the file and is idempotent', () async {
    final src = File('${tmp.path}/REC_001.MOV')..writeAsBytesSync([1, 2, 3, 4]);
    final dir = Directory('${tmp.path}/cap')..createSync();
    final b = await packagePlainVideo(directory: dir.path, videoPath: src.path, scaleReference: const {'type': 'aruco'});
    expect(b.kind, 'video_upload');
    expect(b.files.single.name, 'video.mov');
    expect(src.existsSync(), isFalse);
    final again = await packagePlainVideo(directory: dir.path, videoPath: src.path);
    expect(again.files.single.size, 4);
  });

  group('scale references', () {
    test('distance reference validation', () {
      const ok = DistanceReference(p1: [0, 0, 0], p2: [2, 0, 0], meters: 2.03);
      expect(ok.validate(), isEmpty);
      expect(ok.correction, closeTo(1.015, 1e-9));
      expect(const DistanceReference(p1: [0, 0, 0], p2: [2, 0, 0], meters: 5).validate(), isNotEmpty);
      expect(const DistanceReference(p1: [0, 0, 0], p2: [0.05, 0, 0], meters: 0.05).validate(), isNotEmpty);
      expect(ScaleReference.fromJson(ok.toJson()), isA<DistanceReference>());
    });

    test('ArUco reference validation mirrors the backend', () {
      expect(const ArucoReference(sizeM: 0.2).validate(), isEmpty);
      expect(const ArucoReference(sizeM: 0.01).validate(), isNotEmpty);
      expect(const ArucoReference(sizeM: 0.2, dictionary: 'DICT_7X7_1000').validate(), isNotEmpty);
      expect(const ArucoReference(sizeM: 0.2).toJson(),
          {'type': 'aruco', 'dictionary': 'DICT_4X4_50', 'marker_id': 0, 'size_m': 0.2});
    });
  });

  group('API helpers', () {
    test('server address normalisation', () {
      expect(normalizeServerUrl('twin.example.com'), 'https://twin.example.com');
      expect(normalizeServerUrl(' https://twin.example.com/ '), 'https://twin.example.com');
      expect(normalizeServerUrl('https://twin.example.com/api/v1/'), 'https://twin.example.com');
      expect(normalizeServerUrl('http://192.168.1.20:8000/api'), 'http://192.168.1.20:8000');
      expect(normalizeServerUrl('https://example.com/sdt/api/v1'), 'https://example.com/sdt');
      expect(() => normalizeServerUrl(''), throwsFormatException);
      expect(() => normalizeServerUrl('ftp://x'), throwsFormatException);
    });

    test('plain http is flagged only for non-local hosts', () {
      expect(isInsecureRemote('http://twin.example.com'), isTrue);
      expect(isInsecureRemote('http://192.168.1.20:8000'), isFalse);
      expect(isInsecureRemote('http://localhost:8000'), isFalse);
      expect(isInsecureRemote('https://twin.example.com'), isFalse);
    });

    test('FastAPI error bodies', () {
      final a = ApiClient.parseError(409, '{"detail":{"code":"offset_mismatch","message":"expected 10","received":10}}');
      expect(a.code, 'offset_mismatch');
      expect(receivedFromError(a), 10);
      final b = ApiClient.parseError(422, '{"detail":{"message":"invalid manifest","problems":["manifest.video is missing"]}}');
      expect(b.message, 'invalid manifest: manifest.video is missing');
      final c = ApiClient.parseError(422, '{"detail":[{"loc":["body","owner_consent"],"msg":"Field required"}]}');
      expect(c.message, 'owner_consent: Field required');
      expect(c.code, 'validation_error');
      final d = ApiClient.parseError(502, '<html>Bad gateway</html>');
      expect(d.isTransient, isTrue);
      expect(d.message, contains('502'));
      expect(ApiClient.parseError(401, '{"detail":"invalid email or password"}').message, 'invalid email or password');
    });
  });
}
