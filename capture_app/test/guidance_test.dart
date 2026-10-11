import 'dart:math' as math;

import 'package:capture_app/src/capture/coverage.dart';
import 'package:capture_app/src/capture/geometry.dart';
import 'package:capture_app/src/capture/guidance.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sdt_ar_capture/sdt_ar_capture.dart';

const _intrinsics = [500.0, 500.0, 320.0, 240.0];
const _size = [640, 480];

ArTelemetry sample(
  double ts, {
  double x = 0,
  double y = 1.5,
  double z = 0,
  double yaw = 0,
  double pitch = 0.6,
  String tracking = 'normal',
  String? reason,
  double? light = 1000,
  String lightUnit = 'lumen',
  double? floorY = 0,
  String? thermal,
  int? freeBytes,
  List<double> points = const [],
}) =>
    ArTelemetry(
      ts: ts,
      t: ts,
      pose: CameraPose.lookingAt(x, y, z, yaw: yaw, pitch: pitch).m,
      intrinsics: _intrinsics,
      imageSize: _size,
      tracking: tracking,
      trackingReason: reason,
      light: light,
      lightUnit: lightUnit,
      floorY: floorY,
      recording: true,
      thermal: thermal,
      freeBytes: freeBytes,
      points: points,
    );

/// Walks [engine] along straight segments at [speed] m/s, sampling at 10 Hz.
double walk(GuidanceEngine engine, List<(double, double)> waypoints, {double speed = 0.5, double t0 = 0}) {
  var t = t0;
  for (var i = 0; i + 1 < waypoints.length; i++) {
    final (x0, z0) = waypoints[i];
    final (x1, z1) = waypoints[i + 1];
    final len = math.sqrt((x1 - x0) * (x1 - x0) + (z1 - z0) * (z1 - z0));
    final steps = math.max(1, (len / speed / 0.1).round());
    final yaw = math.atan2(-(x1 - x0), -(z1 - z0));
    for (var s = 0; s < steps; s++) {
      final f = s / steps;
      engine.update(sample(t, x: x0 + (x1 - x0) * f, z: z0 + (z1 - z0) * f, yaw: yaw));
      t += 0.1;
    }
  }
  return t;
}

void main() {
  group('CameraPose', () {
    test('forward, heading and the principal ray agree', () {
      final p = CameraPose.lookingAt(1, 1.5, 2, yaw: math.pi / 2, pitch: 0.3);
      final f = p.forward;
      final ray = p.rayThroughPixel(320, 240, _intrinsics);
      expect(ray.x, closeTo(f.x, 1e-9));
      expect(ray.y, closeTo(f.y, 1e-9));
      expect(ray.z, closeTo(f.z, 1e-9));
      expect(f.y, lessThan(0)); // pitched down
      expect(p.heading, closeTo(math.pi / 2, 1e-9));
      expect(p.position.x, 1);
    });

    test('pixels below the centre look further down (image y points down)', () {
      final p = CameraPose.lookingAt(0, 1.5, 0, pitch: 0.2);
      expect(p.rayThroughPixel(320, 400, _intrinsics).y, lessThan(p.rayThroughPixel(320, 100, _intrinsics).y));
    });

    test('rotation angle between poses', () {
      final a = CameraPose.lookingAt(0, 0, 0, yaw: 0, pitch: 0);
      final b = CameraPose.lookingAt(0, 0, 0, yaw: 0.5, pitch: 0);
      expect(CameraPose.angleBetween(a, b), closeTo(0.5, 1e-9));
      expect(CameraPose.angleBetween(a, a), closeTo(0, 1e-6));
    });
  });

  group('CoverageGrid', () {
    test('a downward view marks floor cells in front of the camera, once per view', () {
      final g = CoverageGrid();
      final pose = CameraPose.lookingAt(0, 1.5, 0, pitch: 0.7);
      final n = g.addView(pose, _intrinsics, _size, 0);
      expect(n, greaterThan(5));
      for (final c in g.cells.values) {
        final (_, cz) = g.centre(c);
        expect(cz, lessThan(0.5)); // looking along −Z
        expect(c.viewpoints.length, 1);
      }
      expect(g.coverageRatio, 0);
      // The same viewpoint again does not make cells "covered".
      g.addView(pose, _intrinsics, _size, 0);
      expect(g.coveredCells, 0);
      // A second viewpoint 1.5 m to the side does.
      g.addView(CameraPose.lookingAt(1.5, 1.5, 0, pitch: 0.7), _intrinsics, _size, 0);
      expect(g.coveredCells, greaterThan(0));
    });

    test('looking at the horizon or with an implausible floor marks nothing', () {
      final g = CoverageGrid();
      expect(g.addView(CameraPose.lookingAt(0, 1.5, 0, pitch: -0.4), _intrinsics, _size, 0), 0);
      expect(g.addView(CameraPose.lookingAt(0, 1.5, 0, pitch: 0.7), _intrinsics, _size, 1.4), 0);
      expect(g.addView(CameraPose.lookingAt(0, 1.5, 0, pitch: 0.7), const [0, 0, 0, 0], _size, 0), 0);
    });

    test('feature points on a wall block the floor behind it', () {
      final open = CoverageGrid(maxRange: 6);
      final walled = CoverageGrid(maxRange: 6);
      // A wall at z = −1.5 (points 0.5–1.8 m high across x = −3…3).
      final pts = <double>[];
      for (var x = -3.0; x <= 3.0; x += 0.1) {
        for (final h in [0.5, 1.0, 1.5]) {
          pts.addAll([x, h, -1.6]);
        }
      }
      walled.addObstaclePoints(pts, 0);
      final pose = CameraPose.lookingAt(0, 1.5, 0, pitch: 0.35);
      open.addView(pose, _intrinsics, _size, 0);
      walled.addView(pose, _intrinsics, _size, 0);
      double farthest(CoverageGrid g) => g.cells.values.map((c) => -g.centre(c).$2).reduce(math.max);
      expect(farthest(open), greaterThan(2.5));
      expect(farthest(walled), lessThan(2.0));
    });

    test('corners of a walked rectangular room', () {
      final engine = GuidanceEngine();
      // 8 m × 5 m room walked along the walls, then a loop through the middle.
      walk(engine, [(0.8, -0.8), (7.2, -0.8), (7.2, -4.2), (0.8, -4.2), (0.8, -0.8), (4, -2.5)], speed: 0.5);
      final corners = engine.corners;
      expect(corners, hasLength(4));
      expect(engine.grid.exploredM2, greaterThan(20));
    });
  });

  group('GuidanceEngine (docs/CAPTURE_BUNDLE.md §5)', () {
    test('a slow walk produces no warnings; stop unlocks after 30 s', () {
      final e = GuidanceEngine();
      walk(e, [(0, 0), (0, -5)], speed: 0.4);
      var snap = e.snapshot();
      expect(snap.prompts.where((p) => p.level == PromptLevel.warning), isEmpty);
      expect(snap.canStop, isFalse);
      expect(snap.prompts.first.kind, PromptKind.keepScanning);
      walk(e, [(0, -5), (0, 0), (0, -5)], speed: 0.4, t0: e.elapsedS + 0.1);
      snap = e.snapshot();
      expect(e.elapsedS, greaterThan(30));
      expect(snap.canStop, isTrue);
      expect(snap.prompts.any((p) => p.kind == PromptKind.keepScanning), isFalse);
      expect(e.fastMotionEvents, 0);
      expect(e.averageSpeed, closeTo(0.4, 0.05));
    });

    test('“Slow down” after > 0.8 m/s sustained for 0.5 s, counted once per episode', () {
      final e = GuidanceEngine();
      var t = walk(e, [(0, 0), (0, -2)], speed: 0.4);
      // 0.3 s burst: not long enough.
      t = walk(e, [(0, -2), (0, -2.4)], speed: 1.3, t0: t);
      t = walk(e, [(0, -2.4), (0, -3)], speed: 0.3, t0: t);
      expect(e.snapshot().prompts.any((p) => p.kind == PromptKind.slowDown), isFalse);
      expect(e.fastMotionEvents, 0);
      t = walk(e, [(0, -3), (0, -5)], speed: 1.3, t0: t);
      expect(e.snapshot().prompts.first.kind, PromptKind.slowDown);
      expect(e.fastMotionEvents, 1);
      walk(e, [(0, -5), (0, -6)], speed: 0.3, t0: t);
      expect(e.snapshot().prompts.any((p) => p.kind == PromptKind.slowDown), isFalse);
      expect(e.fastMotionEvents, 1);
    });

    test('fast turning (> 60°/s) also triggers “Slow down”', () {
      final e = GuidanceEngine();
      for (var i = 0; i < 10; i++) {
        e.update(sample(i * 0.1, yaw: i * 0.2)); // 0.2 rad per 0.1 s ≈ 115°/s
      }
      expect(e.snapshot().prompts.any((p) => p.kind == PromptKind.slowDown), isTrue);
    });

    test('limited tracking and low light', () {
      final e = GuidanceEngine();
      for (var i = 0; i < 6; i++) {
        e.update(sample(i * 0.1, tracking: 'limited', reason: 'insufficient_features'));
      }
      final snap = e.snapshot();
      expect(snap.prompts.first.kind, PromptKind.tracking);
      expect(snap.prompts.first.text, 'Move slower and point at textured areas');
      expect(e.trackingLimitedS, closeTo(0.5, 1e-9));

      final dark = GuidanceEngine();
      for (var i = 0; i < 15; i++) {
        dark.update(sample(i * 0.1, light: 120));
      }
      expect(dark.snapshot().prompts.any((p) => p.kind == PromptKind.lowLight), isTrue);
      final darkAndroid = GuidanceEngine();
      for (var i = 0; i < 15; i++) {
        darkAndroid.update(sample(i * 0.1, light: 0.1, lightUnit: 'pixel_intensity'));
      }
      expect(darkAndroid.snapshot().prompts.any((p) => p.kind == PromptKind.lowLight), isTrue);
    });

    test('a relocalisation jump is not counted as speed', () {
      final e = GuidanceEngine();
      e.update(sample(0));
      e.update(sample(0.1));
      e.update(sample(0.2, tracking: 'limited', reason: 'relocalizing'));
      e.update(sample(0.3, x: 3)); // tracking back, 3 m away
      e.update(sample(0.4, x: 3));
      expect(e.fastMotionEvents, 0);
    });

    test('loop closure and “Do a second loop”', () {
      final e = GuidanceEngine();
      var t = walk(e, [(0, 0), (0, -6)], speed: 0.1); // 60 s away from the start
      t = walk(e, [(0, -6), (0, -5.5)], speed: 0.1, t0: t);
      expect(e.loops, 0);
      expect(e.snapshot().prompts.any((p) => p.kind == PromptKind.secondLoop), isTrue);
      walk(e, [(0, -5.5), (0, -0.5)], speed: 0.5, t0: t);
      expect(e.loops, 1);
    });

    test('heat, storage and the 20-minute limit force a stop', () {
      final hot = GuidanceEngine()..update(sample(1, thermal: 'critical'));
      expect(hot.snapshot().forcedStop, ForcedStop.overheating);
      final full = GuidanceEngine()..update(sample(1, freeBytes: 100 * 1024 * 1024));
      expect(full.snapshot().forcedStop, ForcedStop.storageFull);
      final long = GuidanceEngine()..update(sample(1200));
      expect(long.snapshot().forcedStop, ForcedStop.timeLimit);
      final warm = GuidanceEngine()..update(sample(1, thermal: 'serious', freeBytes: 800 * 1024 * 1024));
      final kinds = warm.snapshot().prompts.map((p) => p.kind).toSet();
      expect(kinds, containsAll([PromptKind.hot, PromptKind.lowStorage]));
      expect(warm.snapshot().forcedStop, isNull);
    });

    test('manifest coverage / quality blocks', () {
      final e = GuidanceEngine();
      walk(e, [(0.8, -0.8), (6, -0.8), (6, -4), (0.8, -4), (0.8, -0.8)], speed: 0.5);
      final cov = e.coverageJson();
      expect(cov.keys, containsAll(['covered_m2', 'explored_extent_m2', 'coverage_ratio', 'loops']));
      expect(cov['loops'], 1);
      expect(cov['coverage_ratio'] as double, inInclusiveRange(0, 1));
      final q = e.qualityJson();
      expect(q.keys, containsAll(['avg_speed_mps', 'fast_motion_events', 'tracking_limited_s']));
    });
  });
}
