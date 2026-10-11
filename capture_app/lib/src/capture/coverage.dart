import 'dart:math' as math;

import 'geometry.dart';

/// One floor cell of the coverage grid.
class CoverageCell {
  CoverageCell(this.ix, this.iz);

  final int ix;
  final int iz;
  int hits = 0;

  /// Distinct viewpoints (camera 1 m cell × 45° heading bucket) that saw this cell; capped at 4.
  final Set<int> viewpoints = <int>{};

  /// Closest horizontal camera distance from which the cell was seen.
  double minViewDistance = double.infinity;
}

/// A corner of the explored extent and whether it was viewed from close enough.
class CornerStatus {
  const CornerStatus(this.x, this.z, {required this.satisfied});

  final double x;
  final double z;
  final bool satisfied;
}

/// Floor coverage on a 0.5 m grid (DT-FR-02): which cells the camera has seen, from how many viewpoints and how
/// close. Rays through a grid of image points are intersected with the floor plane; feature points standing
/// 0.3–2.0 m above the floor (walls, furniture) block rays so floor behind a wall is not counted as seen.
class CoverageGrid {
  CoverageGrid({
    this.cellSize = 0.5,
    this.maxRange = 4.0,
    this.minViewpoints = 2,
    this.samplesX = 9,
    this.samplesY = 7,
    this.obstacleThreshold = 3,
  });

  final double cellSize;
  final double maxRange;
  final int minViewpoints;
  final int samplesX;
  final int samplesY;
  final int obstacleThreshold;

  final Map<int, CoverageCell> cells = <int, CoverageCell>{};
  final Map<int, int> _obstacles = <int, int>{};

  static int key(int ix, int iz) => ((ix + 0x8000) & 0xFFFF) << 16 | ((iz + 0x8000) & 0xFFFF);

  int cellIndex(double v) => (v / cellSize).floor();

  int get exploredCells => cells.length;
  int get coveredCells => cells.values.where((c) => c.viewpoints.length >= minViewpoints).length;
  double get exploredM2 => exploredCells * cellSize * cellSize;
  double get coveredM2 => coveredCells * cellSize * cellSize;
  double get coverageRatio => cells.isEmpty ? 0 : coveredCells / cells.length;

  bool isCovered(CoverageCell c) => c.viewpoints.length >= minViewpoints;

  /// Feature points (flattened x, y, z) between 0.3 and 2.0 m above the floor are obstacle evidence.
  void addObstaclePoints(List<double> flat, double floorY) {
    for (var k = 0; k + 2 < flat.length; k += 3) {
      final h = flat[k + 1] - floorY;
      if (h < 0.3 || h > 2.0) continue;
      final kk = key(cellIndex(flat[k]), cellIndex(flat[k + 2]));
      _obstacles[kk] = (_obstacles[kk] ?? 0) + 1;
    }
  }

  bool _blocked(int kk) => (_obstacles[kk] ?? 0) >= obstacleThreshold;

  static int viewpointKey(CameraPose pose) {
    final p = pose.position;
    final bucket = (((pose.heading + math.pi) / (math.pi / 4)).floor()) % 8;
    final ix = p.x.floor() & 0xFFF;
    final iz = p.z.floor() & 0xFFF;
    return (ix << 15) | (iz << 3) | bucket;
  }

  /// Marks the floor cells visible from [pose]. Returns how many cells were hit.
  int addView(CameraPose pose, List<double> intrinsics, List<int> imageSize, double floorY) {
    if (intrinsics.length != 4 || imageSize.length != 2 || intrinsics[0] <= 0 || intrinsics[1] <= 0) return 0;
    final cam = pose.position;
    if (cam.y - floorY < 0.3) return 0; // implausible floor estimate
    final w = imageSize[0].toDouble();
    final h = imageSize[1].toDouble();
    final vp = viewpointKey(pose);
    final seenNow = <int>{};
    for (var sy = 0; sy < samplesY; sy++) {
      for (var sx = 0; sx < samplesX; sx++) {
        final d = pose.rayThroughPixel((sx + 0.5) / samplesX * w, (sy + 0.5) / samplesY * h, intrinsics);
        if (d.y > -0.05) continue; // at or above the horizon: never reaches the floor
        final t = (floorY - cam.y) / d.y;
        if (t <= 0) continue;
        final hx = cam.x + d.x * t;
        final hz = cam.z + d.z * t;
        final dist = math.sqrt((hx - cam.x) * (hx - cam.x) + (hz - cam.z) * (hz - cam.z));
        if (dist > maxRange) continue;
        final hit = _march(cam.x, cam.z, hx, hz);
        final kk = hit.$1;
        if (!seenNow.add(kk)) continue;
        final cell = cells.putIfAbsent(kk, () => CoverageCell(hit.$2, hit.$3));
        cell.hits++;
        if (cell.viewpoints.length < 4) cell.viewpoints.add(vp);
        final seenDist = hit.$4 ?? dist;
        if (seenDist < cell.minViewDistance) cell.minViewDistance = seenDist;
      }
    }
    return seenNow.length;
  }

  /// Walks from the camera to the floor hit; stops at the first obstacle cell beyond 0.5 m.
  /// Returns (key, ix, iz, distance-if-blocked).
  (int, int, int, double?) _march(double x0, double z0, double x1, double z1) {
    final dx = x1 - x0;
    final dz = z1 - z0;
    final len = math.sqrt(dx * dx + dz * dz);
    final steps = (len / (cellSize / 2)).ceil();
    for (var s = 1; s < steps; s++) {
      final f = s / steps;
      final along = len * f;
      if (along < 0.5) continue;
      final ix = cellIndex(x0 + dx * f);
      final iz = cellIndex(z0 + dz * f);
      final kk = key(ix, iz);
      if (_blocked(kk)) return (kk, ix, iz, along);
    }
    final ix = cellIndex(x1);
    final iz = cellIndex(z1);
    return (key(ix, iz), ix, iz, null);
  }

  /// Centre of a cell in world x / z.
  (double, double) centre(CoverageCell c) => ((c.ix + 0.5) * cellSize, (c.iz + 0.5) * cellSize);

  /// Corners of the explored extent (minimum-area rectangle of the explored cells, trimmed of 2 % outliers per
  /// axis and inset 0.5 m). A corner is satisfied when an explored cell within 1 m of it was seen from ≤ [viewDistance];
  /// corners with no explored cell nearby (e.g. the missing quadrant of an L-shaped room) are not part of the space.
  List<CornerStatus> corners({double viewDistance = 3.0, double minAreaM2 = 6.0}) {
    if (exploredM2 < minAreaM2) return const [];
    final pts = [for (final c in cells.values) centre(c)];
    final hull = _convexHull(pts);
    if (hull.length < 3) return const [];
    // Minimum-area rectangle: one side is collinear with a hull edge.
    var bestArea = double.infinity;
    var bestAngle = 0.0;
    for (var i = 0; i < hull.length; i++) {
      final a = hull[i];
      final b = hull[(i + 1) % hull.length];
      final angle = math.atan2(b.$2 - a.$2, b.$1 - a.$1);
      final (u0, u1, v0, v1) = _extent(hull, angle, 0);
      final area = (u1 - u0) * (v1 - v0);
      if (area < bestArea) {
        bestArea = area;
        bestAngle = angle;
      }
    }
    var (u0, u1, v0, v1) = _extent(pts, bestAngle, 0.02);
    const inset = 0.5;
    if (u1 - u0 > 3 * inset) {
      u0 += inset;
      u1 -= inset;
    }
    if (v1 - v0 > 3 * inset) {
      v0 += inset;
      v1 -= inset;
    }
    final ca = math.cos(bestAngle), sa = math.sin(bestAngle);
    final result = <CornerStatus>[];
    for (final (u, v) in [(u0, v0), (u1, v0), (u1, v1), (u0, v1)]) {
      final x = u * ca - v * sa;
      final z = u * sa + v * ca;
      var near = false;
      var ok = false;
      for (final c in cells.values) {
        final (cx, cz) = centre(c);
        if ((cx - x) * (cx - x) + (cz - z) * (cz - z) <= 1.0) {
          near = true;
          if (c.minViewDistance <= viewDistance) {
            ok = true;
            break;
          }
        }
      }
      result.add(CornerStatus(x, z, satisfied: ok || !near));
    }
    return result;
  }

  /// Extent of points projected on the axes rotated by [angle], trimming [trim] of each tail.
  static (double, double, double, double) _extent(List<(double, double)> pts, double angle, double trim) {
    final ca = math.cos(angle), sa = math.sin(angle);
    final us = [for (final p in pts) p.$1 * ca + p.$2 * sa]..sort();
    final vs = [for (final p in pts) -p.$1 * sa + p.$2 * ca]..sort();
    final lo = (trim * (us.length - 1)).round();
    final hi = us.length - 1 - lo;
    return (us[lo], us[hi], vs[lo], vs[hi]);
  }

  /// Andrew's monotone chain; counter-clockwise, without collinear points.
  static List<(double, double)> _convexHull(List<(double, double)> input) {
    final pts = [...input]..sort((a, b) => a.$1 != b.$1 ? a.$1.compareTo(b.$1) : a.$2.compareTo(b.$2));
    if (pts.length < 3) return pts;
    double cross((double, double) o, (double, double) a, (double, double) b) =>
        (a.$1 - o.$1) * (b.$2 - o.$2) - (a.$2 - o.$2) * (b.$1 - o.$1);
    final lower = <(double, double)>[];
    for (final p in pts) {
      while (lower.length >= 2 && cross(lower[lower.length - 2], lower.last, p) <= 0) {
        lower.removeLast();
      }
      lower.add(p);
    }
    final upper = <(double, double)>[];
    for (final p in pts.reversed) {
      while (upper.length >= 2 && cross(upper[upper.length - 2], upper.last, p) <= 0) {
        upper.removeLast();
      }
      upper.add(p);
    }
    return [...lower.sublist(0, lower.length - 1), ...upper.sublist(0, upper.length - 1)];
  }
}
