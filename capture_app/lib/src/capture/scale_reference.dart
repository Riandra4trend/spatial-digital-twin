import 'dart:math' as math;

/// DT-FR-03 scale reference stored in `manifest.scale_reference` (docs/CAPTURE_BUNDLE.md §2).
sealed class ScaleReference {
  const ScaleReference();

  Map<String, dynamic> toJson();

  /// Short description for the UI.
  String get summary;

  /// Problems that the server would reject (empty = valid).
  List<String> validate();

  static ScaleReference? fromJson(Map<String, dynamic>? j) {
    if (j == null) return null;
    switch (j['type']) {
      case 'distance':
        return DistanceReference(
          p1: [for (final v in j['p1'] as List) (v as num).toDouble()],
          p2: [for (final v in j['p2'] as List) (v as num).toDouble()],
          meters: (j['meters'] as num).toDouble(),
          label: j['label'] as String? ?? '',
        );
      case 'aruco':
        return ArucoReference(
          sizeM: (j['size_m'] as num).toDouble(),
          markerId: (j['marker_id'] as num?)?.toInt() ?? 0,
          dictionary: j['dictionary'] as String? ?? 'DICT_4X4_50',
        );
    }
    return null;
  }
}

/// Two points tapped in AR (world coordinates) and the tape-measured distance between them.
class DistanceReference extends ScaleReference {
  const DistanceReference({required this.p1, required this.p2, required this.meters, this.label = ''});

  final List<double> p1;
  final List<double> p2;
  final double meters;
  final String label;

  /// Distance between the two points as the phone measured it.
  double get arDistance {
    if (p1.length != 3 || p2.length != 3) return 0;
    final dx = p1[0] - p2[0], dy = p1[1] - p2[1], dz = p1[2] - p2[2];
    return math.sqrt(dx * dx + dy * dy + dz * dz);
  }

  /// Ratio between the tape and the AR measurement (1.0 = AR scale already right).
  double get correction => arDistance > 0 ? meters / arDistance : 1;

  @override
  Map<String, dynamic> toJson() => {
        'type': 'distance',
        'p1': p1,
        'p2': p2,
        'meters': meters,
        if (label.isNotEmpty) 'label': label,
      };

  @override
  String get summary => '${label.isEmpty ? 'Reference' : label}: ${meters.toStringAsFixed(2)} m';

  @override
  List<String> validate() {
    final out = <String>[];
    if (p1.length != 3 || p2.length != 3) out.add('Set both points.');
    if (!(meters > 0.1 && meters < 100)) out.add('The measured distance must be between 0.1 m and 100 m.');
    if (arDistance > 0 && arDistance < 0.1) out.add('The two points are too close together; pick points further apart.');
    if (arDistance > 0 && (correction < 0.7 || correction > 1.4)) {
      out.add('The tape value differs from what the phone measured (${arDistance.toStringAsFixed(2)} m) by more '
          'than 30 % — check the points and the value.');
    }
    return out;
  }
}

const List<String> arucoDictionaries = ['DICT_4X4_50', 'DICT_5X5_100', 'DICT_6X6_250', 'DICT_ARUCO_ORIGINAL'];

/// A printed ArUco marker that appears in the video.
class ArucoReference extends ScaleReference {
  const ArucoReference({required this.sizeM, this.markerId = 0, this.dictionary = 'DICT_4X4_50'});

  final double sizeM;
  final int markerId;
  final String dictionary;

  @override
  Map<String, dynamic> toJson() => {'type': 'aruco', 'dictionary': dictionary, 'marker_id': markerId, 'size_m': sizeM};

  @override
  String get summary => 'ArUco #$markerId ($dictionary), ${(sizeM * 100).toStringAsFixed(1)} cm';

  @override
  List<String> validate() => [
        if (!(sizeM >= 0.03 && sizeM <= 2.0)) 'The marker size must be between 3 cm and 200 cm.',
        if (!arucoDictionaries.contains(dictionary)) 'Unsupported ArUco dictionary.',
        if (markerId < 0 || markerId > 999) 'The marker id must be between 0 and 999.',
      ];
}
