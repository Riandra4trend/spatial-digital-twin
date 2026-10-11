import 'dart:math' as math;

/// Small 3D vector (AR world: metres, +Y up).
class Vec3 {
  const Vec3(this.x, this.y, this.z);

  final double x;
  final double y;
  final double z;

  Vec3 operator +(Vec3 o) => Vec3(x + o.x, y + o.y, z + o.z);
  Vec3 operator -(Vec3 o) => Vec3(x - o.x, y - o.y, z - o.z);
  Vec3 operator *(double s) => Vec3(x * s, y * s, z * s);

  double dot(Vec3 o) => x * o.x + y * o.y + z * o.z;
  double get length => math.sqrt(x * x + y * y + z * z);

  /// Distance in the floor plane (x, z).
  double horizontalDistanceTo(Vec3 o) {
    final dx = x - o.x;
    final dz = z - o.z;
    return math.sqrt(dx * dx + dz * dz);
  }

  @override
  String toString() => 'Vec3(${x.toStringAsFixed(3)}, ${y.toStringAsFixed(3)}, ${z.toStringAsFixed(3)})';
}

/// Camera-to-world pose from a column-major 4×4 matrix with OpenGL camera axes (+X right, +Y up, −Z forward).
/// Element (row r, column c) is `m[c * 4 + r]`.
class CameraPose {
  CameraPose(this.m) : assert(m.length == 16, 'a pose has 16 numbers');

  final List<double> m;

  Vec3 get position => Vec3(m[12], m[13], m[14]);

  /// Rotates a camera-space direction into the world.
  Vec3 rotate(Vec3 v) => Vec3(
        m[0] * v.x + m[4] * v.y + m[8] * v.z,
        m[1] * v.x + m[5] * v.y + m[9] * v.z,
        m[2] * v.x + m[6] * v.y + m[10] * v.z,
      );

  /// Viewing direction (camera −Z) in world coordinates.
  Vec3 get forward => Vec3(-m[8], -m[9], -m[10]);

  /// Heading of the viewing direction in the floor plane, radians (0 = world −Z, counter-clockwise from above).
  double get heading {
    final f = forward;
    return math.atan2(-f.x, -f.z);
  }

  /// World direction of the ray through image pixel (u, v) for pinhole intrinsics [fx, fy, cx, cy] (image y down).
  Vec3 rayThroughPixel(double u, double v, List<double> intrinsics) {
    final fx = intrinsics[0];
    final fy = intrinsics[1];
    final cx = intrinsics[2];
    final cy = intrinsics[3];
    return rotate(Vec3((u - cx) / fx, -(v - cy) / fy, -1));
  }

  /// Rotation angle between two poses, radians: acos((trace(Raᵀ·Rb) − 1) / 2).
  static double angleBetween(CameraPose a, CameraPose b) {
    var trace = 0.0;
    for (var c = 0; c < 3; c++) {
      for (var r = 0; r < 3; r++) {
        trace += a.m[c * 4 + r] * b.m[c * 4 + r];
      }
    }
    return math.acos(((trace - 1) / 2).clamp(-1.0, 1.0));
  }

  /// Identity rotation at a position, looking along −Z (handy for tests).
  factory CameraPose.at(double x, double y, double z) =>
      CameraPose([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, y, z, 1]);

  /// Camera at (x, y, z) turned by [yaw] about +Y and pitched down by [pitch] radians.
  factory CameraPose.lookingAt(double x, double y, double z, {double yaw = 0, double pitch = 0}) {
    // R = Ry(yaw) · Rx(−pitch); columns are the camera axes in world coordinates.
    final cy = math.cos(yaw), sy = math.sin(yaw), cp = math.cos(pitch), sp = math.sin(pitch);
    final xAxis = [cy, 0.0, -sy];
    final yAxis = [-sy * sp, cp, -cy * sp];
    final zAxis = [sy * cp, sp, cy * cp];
    return CameraPose([
      xAxis[0], xAxis[1], xAxis[2], 0, //
      yAxis[0], yAxis[1], yAxis[2], 0,
      zAxis[0], zAxis[1], zAxis[2], 0,
      x, y, z, 1,
    ]);
  }
}
