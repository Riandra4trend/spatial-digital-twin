import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../../capture/guidance.dart';

/// Top-down coverage mini-map: green cells were seen from ≥ 2 viewpoints, red ones only once; the line is the
/// walked path, the ring the loop-closure radius around the start, orange circles are corners still to cover.
class CoverageMap extends StatelessWidget {
  const CoverageMap({super.key, required this.engine, required this.revision, this.size = 150});

  final GuidanceEngine engine;

  /// Bump to repaint (the engine is mutated in place).
  final int revision;
  final double size;

  @override
  Widget build(BuildContext context) {
    return Semantics(
      label: 'Coverage map: ${(engine.grid.coverageRatio * 100).round()} percent covered',
      child: ClipRRect(
        borderRadius: BorderRadius.circular(12),
        child: ColoredBox(
          color: Colors.black.withValues(alpha: 0.55),
          child: CustomPaint(size: Size.square(size), painter: _CoveragePainter(engine, revision)),
        ),
      ),
    );
  }
}

class _CoveragePainter extends CustomPainter {
  _CoveragePainter(this.engine, this.revision);

  final GuidanceEngine engine;
  final int revision;

  @override
  void paint(Canvas canvas, Size size) {
    final grid = engine.grid;
    final cells = grid.cells.values.toList();
    final pose = engine.lastPose;
    if (cells.isEmpty && engine.path.isEmpty) {
      final tp = TextPainter(
        text: const TextSpan(text: 'coverage', style: TextStyle(color: Colors.white70, fontSize: 11)),
        textDirection: TextDirection.ltr,
      )..layout();
      tp.paint(canvas, Offset((size.width - tp.width) / 2, (size.height - tp.height) / 2));
      return;
    }
    var minX = double.infinity, maxX = -double.infinity, minZ = double.infinity, maxZ = -double.infinity;
    void include(double x, double z) {
      minX = math.min(minX, x);
      maxX = math.max(maxX, x);
      minZ = math.min(minZ, z);
      maxZ = math.max(maxZ, z);
    }

    for (final c in cells) {
      include(c.ix * grid.cellSize, c.iz * grid.cellSize);
      include((c.ix + 1) * grid.cellSize, (c.iz + 1) * grid.cellSize);
    }
    for (final p in engine.path) {
      include(p.x, p.z);
    }
    if (pose != null) include(pose.position.x, pose.position.z);
    const pad = 0.6;
    minX -= pad;
    maxX += pad;
    minZ -= pad;
    maxZ += pad;
    final scale = math.min(size.width / math.max(maxX - minX, 2), size.height / math.max(maxZ - minZ, 2));
    final cx = (minX + maxX) / 2, cz = (minZ + maxZ) / 2;
    Offset toScreen(double x, double z) => Offset((x - cx) * scale + size.width / 2, (z - cz) * scale + size.height / 2);

    final covered = Paint()..color = const Color(0xFF22C55E).withValues(alpha: 0.75);
    final thin = Paint()..color = const Color(0xFFEF4444).withValues(alpha: 0.70);
    final cell = grid.cellSize * scale;
    for (final c in cells) {
      final o = toScreen(c.ix * grid.cellSize, c.iz * grid.cellSize);
      canvas.drawRect(Rect.fromLTWH(o.dx, o.dy, cell + 0.5, cell + 0.5), grid.isCovered(c) ? covered : thin);
    }

    if (engine.path.length > 1) {
      final path = Path()..moveTo(toScreen(engine.path.first.x, engine.path.first.z).dx, toScreen(engine.path.first.x, engine.path.first.z).dy);
      for (final p in engine.path.skip(1)) {
        final o = toScreen(p.x, p.z);
        path.lineTo(o.dx, o.dy);
      }
      canvas.drawPath(
          path,
          Paint()
            ..style = PaintingStyle.stroke
            ..strokeWidth = 1.5
            ..color = Colors.white.withValues(alpha: 0.85));
    }

    final start = engine.start;
    if (start != null) {
      canvas.drawCircle(
          toScreen(start.x, start.z),
          engine.config.loopReturnRadius * scale,
          Paint()
            ..style = PaintingStyle.stroke
            ..strokeWidth = 1
            ..color = Colors.white54);
    }

    for (final c in engine.corners) {
      final o = toScreen(c.x, c.z);
      if (c.satisfied) {
        canvas.drawCircle(o, 2.5, Paint()..color = const Color(0xFF22C55E));
      } else {
        canvas.drawCircle(
            o,
            5,
            Paint()
              ..style = PaintingStyle.stroke
              ..strokeWidth = 2
              ..color = const Color(0xFFF59E0B));
      }
    }

    if (pose != null) {
      final o = toScreen(pose.position.x, pose.position.z);
      final f = pose.forward;
      final len = math.sqrt(f.x * f.x + f.z * f.z);
      if (len > 1e-3) {
        final tip = o + Offset(f.x / len, f.z / len) * 12;
        canvas.drawLine(
            o,
            tip,
            Paint()
              ..color = const Color(0xFF60A5FA)
              ..strokeWidth = 2.5
              ..strokeCap = StrokeCap.round);
      }
      canvas.drawCircle(o, 4, Paint()..color = const Color(0xFF3B82F6));
      canvas.drawCircle(
          o,
          4,
          Paint()
            ..style = PaintingStyle.stroke
            ..color = Colors.white);
    }
  }

  @override
  bool shouldRepaint(_CoveragePainter old) => old.revision != revision || old.engine != engine;
}
