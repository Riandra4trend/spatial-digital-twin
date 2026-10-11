import 'dart:io';
import 'dart:typed_data';

/// CRC-32 (IEEE 802.3), as used by ZIP and PNG.
class Crc32 {
  static final Uint32List _table = () {
    final t = Uint32List(256);
    for (var n = 0; n < 256; n++) {
      var c = n;
      for (var k = 0; k < 8; k++) {
        c = (c & 1) != 0 ? 0xEDB88320 ^ (c >> 1) : c >> 1;
      }
      t[n] = c;
    }
    return t;
  }();

  int _crc = 0xFFFFFFFF;

  void add(List<int> bytes) {
    var c = _crc;
    for (final b in bytes) {
      c = _table[(c ^ b) & 0xFF] ^ (c >> 8);
    }
    _crc = c;
  }

  int get value => (_crc ^ 0xFFFFFFFF) & 0xFFFFFFFF;

  static int of(List<int> bytes) => (Crc32()..add(bytes)).value;
}

class ZipEntrySource {
  const ZipEntrySource(this.name, this.path);

  /// Name inside the archive (forward slashes, no leading slash, no `..`).
  final String name;
  final String path;
}

class ZipTooLargeException implements Exception {
  const ZipTooLargeException(this.message);

  final String message;

  @override
  String toString() => message;
}

/// Writes an uncompressed ("stored") ZIP. PNGs are already compressed, so storing is both fastest and smallest.
/// Classic ZIP limits apply (< 4 GiB, < 65 535 entries); [ZipTooLargeException] otherwise.
Future<int> writeStoredZip(String outPath, List<ZipEntrySource> entries, {void Function(int done, int total)? onProgress}) async {
  if (entries.length > 0xFFFF) throw ZipTooLargeException('too many files for a ZIP (${entries.length})');
  final sink = File(outPath).openWrite();
  final central = BytesBuilder(copy: false);
  var offset = 0;
  final now = DateTime.now();
  final dosTime = (now.hour << 11) | (now.minute << 5) | (now.second ~/ 2);
  final dosDate = (((now.year - 1980).clamp(0, 127)) << 9) | (now.month << 5) | now.day;
  try {
    for (var i = 0; i < entries.length; i++) {
      final e = entries[i];
      if (e.name.isEmpty || e.name.startsWith('/') || e.name.split('/').contains('..')) {
        throw ArgumentError('unsafe zip entry name: ${e.name}');
      }
      final data = await File(e.path).readAsBytes();
      final name = Uint8List.fromList(e.name.codeUnits);
      final crc = Crc32.of(data);
      final header = ByteData(30)
        ..setUint32(0, 0x04034b50, Endian.little)
        ..setUint16(4, 20, Endian.little) // version needed
        ..setUint16(6, 0, Endian.little) // flags
        ..setUint16(8, 0, Endian.little) // stored
        ..setUint16(10, dosTime, Endian.little)
        ..setUint16(12, dosDate, Endian.little)
        ..setUint32(14, crc, Endian.little)
        ..setUint32(18, data.length, Endian.little)
        ..setUint32(22, data.length, Endian.little)
        ..setUint16(26, name.length, Endian.little)
        ..setUint16(28, 0, Endian.little);
      if (offset + 30 + name.length + data.length > 0xFFFFFFFF) {
        throw const ZipTooLargeException('the depth archive would exceed 4 GiB');
      }
      final cd = ByteData(46)
        ..setUint32(0, 0x02014b50, Endian.little)
        ..setUint16(4, 20, Endian.little) // version made by
        ..setUint16(6, 20, Endian.little) // version needed
        ..setUint16(8, 0, Endian.little)
        ..setUint16(10, 0, Endian.little)
        ..setUint16(12, dosTime, Endian.little)
        ..setUint16(14, dosDate, Endian.little)
        ..setUint32(16, crc, Endian.little)
        ..setUint32(20, data.length, Endian.little)
        ..setUint32(24, data.length, Endian.little)
        ..setUint16(28, name.length, Endian.little)
        ..setUint16(30, 0, Endian.little) // extra
        ..setUint16(32, 0, Endian.little) // comment
        ..setUint16(34, 0, Endian.little) // disk
        ..setUint16(36, 0, Endian.little) // internal attributes
        ..setUint32(38, 0, Endian.little) // external attributes
        ..setUint32(42, offset, Endian.little);
      central
        ..add(cd.buffer.asUint8List())
        ..add(name);
      sink
        ..add(header.buffer.asUint8List())
        ..add(name)
        ..add(data);
      offset += 30 + name.length + data.length;
      onProgress?.call(i + 1, entries.length);
      if (i % 64 == 63) await sink.flush();
    }
    final cdBytes = central.takeBytes();
    if (offset + cdBytes.length + 22 > 0xFFFFFFFF) throw const ZipTooLargeException('the depth archive would exceed 4 GiB');
    final end = ByteData(22)
      ..setUint32(0, 0x06054b50, Endian.little)
      ..setUint16(4, 0, Endian.little)
      ..setUint16(6, 0, Endian.little)
      ..setUint16(8, entries.length, Endian.little)
      ..setUint16(10, entries.length, Endian.little)
      ..setUint32(12, cdBytes.length, Endian.little)
      ..setUint32(16, offset, Endian.little)
      ..setUint16(20, 0, Endian.little);
    sink
      ..add(cdBytes)
      ..add(end.buffer.asUint8List());
    await sink.flush();
    await sink.close();
    return offset + cdBytes.length + 22;
  } catch (_) {
    await sink.close();
    try {
      await File(outPath).delete();
    } on FileSystemException {
      // already gone
    }
    rethrow;
  }
}
