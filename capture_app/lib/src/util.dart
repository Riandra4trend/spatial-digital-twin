import 'dart:math';

const String appVersion = '1.0.0';

final Random _random = Random.secure();

/// Sortable unique id: milliseconds since epoch + 48 random bits.
String newId() {
  final ts = DateTime.now().toUtc().millisecondsSinceEpoch.toRadixString(36).padLeft(9, '0');
  final rnd = List.generate(6, (_) => _random.nextInt(256).toRadixString(16).padLeft(2, '0')).join();
  return '$ts$rnd';
}

String formatBytes(num bytes) {
  if (bytes < 1024) return '${bytes.toInt()} B';
  const units = ['KB', 'MB', 'GB', 'TB'];
  var v = bytes / 1024;
  var i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return '${v.toStringAsFixed(v >= 100 ? 0 : 1)} ${units[i]}';
}

String formatDuration(Duration d) {
  final h = d.inHours;
  final m = d.inMinutes.remainder(60).toString().padLeft(2, '0');
  final s = d.inSeconds.remainder(60).toString().padLeft(2, '0');
  return h > 0 ? '$h:$m:$s' : '$m:$s';
}

String formatSeconds(double seconds) => formatDuration(Duration(milliseconds: (seconds * 1000).round()));

/// UTC timestamp in the `2026-10-04T08:12:03Z` form used by the capture manifest.
String isoUtc(DateTime t) {
  final u = t.toUtc();
  String two(int v) => v.toString().padLeft(2, '0');
  return '${u.year.toString().padLeft(4, '0')}-${two(u.month)}-${two(u.day)}T${two(u.hour)}:${two(u.minute)}:${two(u.second)}Z';
}

double roundTo(double v, int digits) {
  final f = pow(10, digits).toDouble();
  return (v * f).roundToDouble() / f;
}
