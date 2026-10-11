import 'dart:math' as math;

import 'package:sdt_ar_capture/sdt_ar_capture.dart';

import 'coverage.dart';
import 'geometry.dart';

/// Thresholds from docs/CAPTURE_BUNDLE.md §5 (the server re-checks the same ones in the quality report).
class GuidanceConfig {
  const GuidanceConfig({
    this.maxLinearSpeed = 0.8,
    this.maxAngularSpeedDeg = 60,
    this.sustainS = 0.5,
    this.cornerViewDistance = 3.0,
    this.minCoverageRatio = 0.8,
    this.loopReturnRadius = 1.5,
    this.loopLeaveRadius = 3.0,
    this.loopCheckAfterS = 60,
    this.minRecordingS = 30,
    this.maxRecordingS = 19 * 60 + 50,
    this.lowLightLumen = 250,
    this.lowLightPixelIntensity = 0.2,
    this.assumedCameraHeight = 1.4,
    this.lowStorageBytes = 1024 * 1024 * 1024,
    this.criticalStorageBytes = 300 * 1024 * 1024,
  });

  final double maxLinearSpeed;
  final double maxAngularSpeedDeg;
  final double sustainS;
  final double cornerViewDistance;
  final double minCoverageRatio;
  final double loopReturnRadius;
  final double loopLeaveRadius;
  final double loopCheckAfterS;
  final double minRecordingS;

  /// The server accepts videos up to 20 minutes.
  final double maxRecordingS;
  final double lowLightLumen;
  final double lowLightPixelIntensity;

  /// Used for the floor height until a floor plane is detected.
  final double assumedCameraHeight;
  final int lowStorageBytes;
  final int criticalStorageBytes;
}

enum PromptKind {
  tracking,
  lowLight,
  slowDown,
  keepScanning,
  coverCorners,
  secondLoop,
  hot,
  lowStorage,
  timeLimit,
}

enum PromptLevel { warning, info }

class GuidancePrompt {
  const GuidancePrompt(this.kind, this.text, this.level);

  final PromptKind kind;
  final String text;
  final PromptLevel level;
}

/// Why recording must stop now (null = keep going).
enum ForcedStop { timeLimit, overheating, storageFull }

/// Live guidance state after the latest telemetry sample.
class GuidanceSnapshot {
  const GuidanceSnapshot({
    required this.elapsedS,
    required this.prompts,
    required this.canStop,
    required this.coverageRatio,
    required this.coveredM2,
    required this.exploredM2,
    required this.loops,
    required this.corners,
    required this.linearSpeed,
    required this.angularSpeedDeg,
    required this.tracking,
    this.forcedStop,
  });

  final double elapsedS;

  /// Most important first.
  final List<GuidancePrompt> prompts;
  final bool canStop;
  final double coverageRatio;
  final double coveredM2;
  final double exploredM2;
  final int loops;
  final List<CornerStatus> corners;
  final double linearSpeed;
  final double angularSpeedDeg;
  final String tracking;
  final ForcedStop? forcedStop;

  GuidancePrompt? get primary => prompts.isEmpty ? null : prompts.first;
}

/// Turns AR telemetry into capture prompts, coverage and the quality numbers stored in the manifest.
class GuidanceEngine {
  GuidanceEngine({this.config = const GuidanceConfig(), CoverageGrid? grid}) : grid = grid ?? CoverageGrid();

  final GuidanceConfig config;
  final CoverageGrid grid;

  /// Camera path in the floor plane (one point every ≥ 0.25 m) for the mini-map.
  final List<Vec3> path = <Vec3>[];
  Vec3? start;
  CameraPose? lastPose;

  double _elapsed = 0;
  double? _firstTs;
  double? _lastTs;
  CameraPose? _prevPose;
  double _lin = 0;
  double _ang = 0;
  double _fastRun = 0;
  bool _fastActive = false;
  int _fastEvents = 0;
  double _limitedS = 0;
  double _limitedRun = 0;
  double _lowLightRun = 0;
  double _distance = 0;
  double _movingTime = 0;
  bool _leftStart = false;
  int _loops = 0;
  double? _floorY;
  double? _startCamY;
  String _tracking = 'not_available';
  String? _trackingReason;
  String? _thermal;
  int? _freeBytes;
  List<CornerStatus>? _corners;
  double _cornersAt = -10;

  double get elapsedS => _elapsed;
  int get fastMotionEvents => _fastEvents;
  double get trackingLimitedS => _limitedS;
  int get loops => _loops;
  double? get floorY => _floorY;
  double get averageSpeed => _movingTime > 0 ? _distance / _movingTime : 0;

  void update(ArTelemetry s) {
    _firstTs ??= s.ts;
    final elapsed = s.t ?? (s.ts - _firstTs!);
    if (elapsed > _elapsed) _elapsed = elapsed;
    var dt = _lastTs == null ? 0.0 : s.ts - _lastTs!;
    _lastTs = s.ts;
    if (dt < 0 || dt > 1.5) {
      dt = 0; // gap (interruption): never compute speeds across it
      _prevPose = null;
      _fastRun = 0;
    }
    _tracking = s.tracking;
    _trackingReason = s.trackingReason;
    _thermal = s.thermal;
    _freeBytes = s.freeBytes ?? _freeBytes;

    if (!s.isNormal) {
      _limitedS += dt;
      _limitedRun += dt;
      _prevPose = null; // relocalisation can jump; do not turn it into speed
    } else {
      _limitedRun = 0;
    }

    final light = s.light;
    final low = light != null &&
        (s.lightUnit == 'lumen' ? light < config.lowLightLumen : light < config.lowLightPixelIntensity);
    _lowLightRun = low ? _lowLightRun + dt : 0;

    if (s.pose.length != 16 || !s.isNormal) return;
    final pose = CameraPose(s.pose);
    final pos = pose.position;
    lastPose = pose;

    final prev = _prevPose;
    if (prev != null && dt > 0) {
      final step = (pos - prev.position).length;
      final v = step / dt;
      final w = CameraPose.angleBetween(prev, pose) / dt * 180 / math.pi;
      _lin = 0.6 * v + 0.4 * _lin;
      _ang = 0.6 * w + 0.4 * _ang;
      final fast = _lin > config.maxLinearSpeed || _ang > config.maxAngularSpeedDeg;
      _fastRun = fast ? _fastRun + dt : 0;
      if (_fastRun >= config.sustainS) {
        if (!_fastActive) {
          _fastActive = true;
          _fastEvents++;
        }
      } else if (!fast) {
        _fastActive = false;
      }
      if (v < 3.0) {
        _distance += step;
        _movingTime += dt;
      }
    }
    _prevPose = pose;

    start ??= pos;
    _startCamY ??= pos.y;
    final dStart = pos.horizontalDistanceTo(start!);
    if (!_leftStart && dStart > config.loopLeaveRadius) _leftStart = true;
    if (_leftStart && dStart < config.loopReturnRadius) {
      _loops++;
      _leftStart = false;
    }
    if (path.isEmpty || path.last.horizontalDistanceTo(pos) >= 0.25) path.add(pos);

    final floor = s.floorY ?? (_startCamY! - config.assumedCameraHeight);
    _floorY = floor;
    if (s.points.isNotEmpty) grid.addObstaclePoints(s.points, floor);
    grid.addView(pose, s.intrinsics, s.imageSize, floor);
  }

  List<CornerStatus> get corners {
    // The corner search scans all cells; refresh at most once per second.
    if (_corners == null || _elapsed - _cornersAt >= 1.0) {
      _corners = grid.corners(viewDistance: config.cornerViewDistance);
      _cornersAt = _elapsed;
    }
    return _corners!;
  }

  GuidanceSnapshot snapshot() {
    final prompts = <GuidancePrompt>[];
    if (_tracking != 'normal' && (_limitedRun > 0.3 || _trackingReason == 'initializing' || _lastTs == null)) {
      prompts.add(GuidancePrompt(PromptKind.tracking, _trackingText(), PromptLevel.warning));
    }
    if (_lowLightRun >= 1.0) {
      prompts.add(const GuidancePrompt(PromptKind.lowLight, 'Turn on more lights', PromptLevel.warning));
    }
    if (_fastActive) prompts.add(const GuidancePrompt(PromptKind.slowDown, 'Slow down', PromptLevel.warning));

    ForcedStop? forced;
    if (_thermal == 'critical') {
      forced = ForcedStop.overheating;
    } else if (_thermal == 'serious') {
      prompts.add(const GuidancePrompt(PromptKind.hot, 'The phone is hot — finish soon', PromptLevel.warning));
    }
    final free = _freeBytes;
    if (free != null && free < config.criticalStorageBytes) {
      forced = ForcedStop.storageFull;
    } else if (free != null && free < config.lowStorageBytes) {
      prompts.add(const GuidancePrompt(PromptKind.lowStorage, 'Storage is almost full', PromptLevel.warning));
    }
    if (_elapsed >= config.maxRecordingS) {
      forced = ForcedStop.timeLimit;
    } else if (_elapsed >= config.maxRecordingS - 120) {
      final left = (config.maxRecordingS - _elapsed).ceil();
      prompts.add(GuidancePrompt(PromptKind.timeLimit, 'Time limit in ${left}s — finish the loop', PromptLevel.warning));
    }

    final canStop = _elapsed >= config.minRecordingS;
    final ratio = grid.coverageRatio;
    final explored = grid.exploredM2;
    final cs = corners;
    if (!canStop) {
      prompts.add(const GuidancePrompt(PromptKind.keepScanning, 'Keep scanning', PromptLevel.info));
    } else {
      if (_elapsed > 45 && cs.any((c) => !c.satisfied)) {
        prompts.add(const GuidancePrompt(PromptKind.coverCorners, 'Cover the corners', PromptLevel.info));
      }
      final lowCoverage = explored >= 4 && ratio < config.minCoverageRatio;
      final noLoop = _elapsed > config.loopCheckAfterS && _loops == 0;
      if (lowCoverage || noLoop) {
        prompts.add(GuidancePrompt(
            PromptKind.secondLoop,
            lowCoverage ? 'Do a second loop to fill the red areas' : 'Do a second loop back to where you started',
            PromptLevel.info));
      }
    }
    return GuidanceSnapshot(
      elapsedS: _elapsed,
      prompts: prompts,
      canStop: canStop,
      coverageRatio: ratio,
      coveredM2: grid.coveredM2,
      exploredM2: explored,
      loops: _loops,
      corners: cs,
      linearSpeed: _lin,
      angularSpeedDeg: _ang,
      tracking: _tracking,
      forcedStop: forced,
    );
  }

  String _trackingText() => switch (_trackingReason) {
        null || 'initializing' => 'Move the phone slowly to start tracking',
        'relocalizing' => 'Point the camera at an area you already scanned',
        'insufficient_light' => 'Turn on more lights',
        _ => 'Move slower and point at textured areas',
      };

  /// `manifest.coverage`.
  Map<String, dynamic> coverageJson() => {
        'covered_m2': _r(grid.coveredM2, 2),
        'explored_extent_m2': _r(grid.exploredM2, 2),
        'coverage_ratio': _r(grid.coverageRatio, 3),
        'loops': _loops,
        'corners_missed': corners.where((c) => !c.satisfied).length,
      };

  /// `manifest.quality`.
  Map<String, dynamic> qualityJson() => {
        'avg_speed_mps': _r(averageSpeed, 3),
        'fast_motion_events': _fastEvents,
        'tracking_limited_s': _r(_limitedS, 1),
      };

  /// Human-readable issues for the review screen.
  List<String> reviewWarnings() {
    final out = <String>[];
    if (_elapsed < 60) out.add('Short walkthrough (${_elapsed.toStringAsFixed(0)} s) — small rooms only.');
    if (grid.exploredM2 >= 4 && grid.coverageRatio < config.minCoverageRatio) {
      out.add('Only ${(grid.coverageRatio * 100).round()} % of the floor was seen from two viewpoints.');
    }
    if (_loops == 0) out.add('The path never returned to the start — loop closure helps accuracy.');
    final missed = corners.where((c) => !c.satisfied).length;
    if (missed > 0) out.add('$missed corner${missed == 1 ? '' : 's'} not viewed from within 3 m.');
    if (_fastEvents > 5) out.add('$_fastEvents fast-motion moments — some frames may be blurred.');
    if (_elapsed > 0 && _limitedS / _elapsed > 0.1) {
      out.add('Tracking was limited for ${_limitedS.toStringAsFixed(0)} s; those frames are not used for geometry.');
    }
    return out;
  }

  static double _r(double v, int digits) {
    final f = math.pow(10, digits).toDouble();
    return (v * f).roundToDouble() / f;
  }
}
