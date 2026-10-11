import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:http/http.dart' as http;

import '../util.dart';
import 'models.dart';

/// An API or network failure. [status] 0 means the server could not be reached.
class ApiException implements Exception {
  const ApiException(this.status, this.message, {this.code, this.detail});

  final int status;
  final String message;

  /// Machine-readable code from `{"detail": {"code": …}}` (e.g. `offset_mismatch`, `checksum_mismatch`).
  final String? code;
  final Object? detail;

  bool get isNetwork => status == 0;
  bool get isUnauthorized => status == 401;

  /// Worth retrying later without changing anything.
  bool get isTransient => status == 0 || status == 408 || status == 429 || status == 502 || status == 503 || status == 504 || status == 500;

  @override
  String toString() => message;
}

/// Turns what the user typed into the server origin: `twin.example.com`, `https://twin.example.com/`,
/// `https://twin.example.com/api/v1` → `https://twin.example.com`.
String normalizeServerUrl(String input) {
  var s = input.trim();
  if (s.isEmpty) throw const FormatException('Enter the server address');
  if (!s.contains('://')) s = 'https://$s';
  final uri = Uri.tryParse(s);
  if (uri == null || uri.host.isEmpty || (uri.scheme != 'http' && uri.scheme != 'https')) {
    throw const FormatException('Not a valid server address');
  }
  var path = uri.path;
  while (path.endsWith('/')) {
    path = path.substring(0, path.length - 1);
  }
  for (final suffix in const ['/api/v1', '/api']) {
    if (path.endsWith(suffix)) {
      path = path.substring(0, path.length - suffix.length);
      break;
    }
  }
  return Uri(scheme: uri.scheme, host: uri.host, port: uri.hasPort ? uri.port : null, path: path).toString();
}

/// True for plain-HTTP servers that are not on the local network (credentials would travel unencrypted).
bool isInsecureRemote(String origin) {
  final uri = Uri.parse(origin);
  if (uri.scheme != 'http') return false;
  final h = uri.host;
  return !(h == 'localhost' ||
      h.endsWith('.local') ||
      h.startsWith('10.') ||
      h.startsWith('192.168.') ||
      RegExp(r'^172\.(1[6-9]|2\d|3[01])\.').hasMatch(h) ||
      h == '127.0.0.1');
}

class ApiClient {
  ApiClient({http.Client? client, this.timeout = const Duration(seconds: 30)}) : _client = client ?? http.Client();

  final http.Client _client;
  final Duration timeout;

  /// Server origin, e.g. `https://twin.example.com`.
  String? baseUrl;
  String? token;

  /// Called when an authenticated request is rejected with 401 (expired or revoked token).
  void Function()? onUnauthorized;

  Uri _uri(String path, [Map<String, String>? query]) {
    final base = baseUrl;
    if (base == null) throw const ApiException(0, 'No server is configured');
    final u = Uri.parse('$base/api/v1$path');
    return query == null ? u : u.replace(queryParameters: query);
  }

  Map<String, String> _headers({bool json = false, String? contentType}) {
    final type = contentType ?? (json ? 'application/json' : null);
    final auth = token == null ? null : 'Bearer $token';
    return {
      'Accept': 'application/json',
      'User-Agent': 'sdt-capture/$appVersion',
      'Content-Type': ?type,
      'Authorization': ?auth,
    };
  }

  Future<http.Response> _send(http.BaseRequest req, {Duration? timeout, bool authenticated = true}) async {
    final t = timeout ?? this.timeout;
    http.Response res;
    try {
      final streamed = await _client.send(req).timeout(t);
      res = await http.Response.fromStream(streamed).timeout(t);
    } on TimeoutException {
      throw const ApiException(0, 'The server did not respond in time');
    } on SocketException catch (e) {
      throw ApiException(0, 'Cannot reach the server (${e.osError?.message ?? e.message})');
    } on TlsException catch (e) {
      throw ApiException(0, 'Secure connection failed: ${e.message}');
    } on http.ClientException catch (e) {
      throw ApiException(0, 'Network error: ${e.message}');
    }
    if (res.statusCode >= 200 && res.statusCode < 300) return res;
    final err = parseError(res.statusCode, res.body);
    if (res.statusCode == 401 && authenticated) {
      onUnauthorized?.call();
      throw ApiException(401, 'Your session has expired — sign in again', code: err.code, detail: err.detail);
    }
    throw err;
  }

  /// Parses FastAPI error bodies: `{"detail": "text"}`, `{"detail": {"code", "message", …}}` and validation lists.
  static ApiException parseError(int status, String body) {
    var message = switch (status) {
      403 => 'You do not have permission to do this',
      404 => 'Not found on the server',
      413 => 'Too large for the server',
      429 => 'Too many requests — try again in a minute',
      >= 500 => 'The server had a problem (HTTP $status)',
      _ => 'Request failed (HTTP $status)',
    };
    String? code;
    Object? detail;
    try {
      final decoded = jsonDecode(body);
      detail = decoded is Map ? decoded['detail'] : null;
      if (detail is String && detail.isNotEmpty) {
        message = detail;
      } else if (detail is Map) {
        code = detail['code'] as String?;
        final m = detail['message'];
        if (m is String && m.isNotEmpty) message = m;
        final problems = detail['problems'] ?? detail['files'];
        if (problems is List && problems.isNotEmpty) message = '$message: ${problems.join('; ')}';
      } else if (detail is List && detail.isNotEmpty) {
        code = 'validation_error';
        message = detail.map((e) {
          if (e is! Map) return '$e';
          final loc = (e['loc'] as List?)?.skip(1).join('.') ?? '';
          return loc.isEmpty ? '${e['msg']}' : '$loc: ${e['msg']}';
        }).join('; ');
      }
    } on FormatException {
      // not JSON (proxy error page): keep the generic message
    }
    return ApiException(status, message, code: code, detail: detail);
  }

  Future<dynamic> _json(String method, String path, {Object? body, Duration? timeout, bool authenticated = true}) async {
    final req = http.Request(method, _uri(path));
    req.headers.addAll(_headers(json: body != null));
    if (body != null) req.body = jsonEncode(body);
    final res = await _send(req, timeout: timeout, authenticated: authenticated);
    return res.body.isEmpty ? null : jsonDecode(utf8.decode(res.bodyBytes));
  }

  // ------------------------------------------------------------------ auth

  Future<LoginResult> login(String email, String password) async {
    final j = await _json('POST', '/auth/login',
        body: {'email': email.trim(), 'password': password}, authenticated: false) as Map<String, dynamic>;
    return LoginResult(
      token: j['access_token'] as String,
      expiresAt: DateTime.tryParse(j['expires_at'] as String? ?? '') ?? DateTime.now().add(const Duration(hours: 12)),
      user: User.fromJson((j['user'] as Map).cast<String, dynamic>()),
    );
  }

  Future<User> me() async => User.fromJson((await _json('GET', '/auth/me') as Map).cast<String, dynamic>());

  // ------------------------------------------------------------------ spaces

  Future<List<Space>> spaces() async {
    final list = await _json('GET', '/spaces') as List;
    return [for (final s in list) Space.fromJson((s as Map).cast<String, dynamic>())];
  }

  Future<Space> createSpace({required String name, required String type, String? address, bool isPrivateHome = false}) async {
    final j = await _json('POST', '/spaces', body: {
      'name': name.trim(),
      'type': type,
      if (address != null && address.trim().isNotEmpty) 'address': address.trim(),
      'is_private_home': isPrivateHome,
    });
    return Space.fromJson((j as Map).cast<String, dynamic>());
  }

  // ------------------------------------------------------------------ scans (docs/CAPTURE_BUNDLE.md §4)

  Future<({ScanInfo scan, UploadSession upload})> createScan({
    required String spaceId,
    required String kind,
    required List<DeclaredFile> files,
    Map<String, dynamic>? manifest,
    Map<String, dynamic>? scaleReference,
    bool ownerConsent = true,
  }) async {
    final j = await _json('POST', '/spaces/$spaceId/scans', body: {
      'kind': kind,
      'owner_consent': ownerConsent,
      'files': [for (final f in files) f.toJson()],
      'manifest': ?manifest,
      'scale_reference': ?scaleReference,
    }) as Map<String, dynamic>;
    return (
      scan: ScanInfo.fromJson((j['scan'] as Map).cast<String, dynamic>()),
      upload: UploadSession.fromJson((j['upload'] as Map).cast<String, dynamic>()),
    );
  }

  Future<UploadSession> uploadState(String scanId) async =>
      UploadSession.fromJson((await _json('GET', '/scans/$scanId/upload') as Map).cast<String, dynamic>());

  /// Appends [bytes] at [offset]. Throws [ApiException] with code `offset_mismatch` (detail.received tells where to
  /// resume), `chunk_too_large`, `not_uploading`, … on rejection.
  Future<ChunkResult> putChunk(String scanId, String name, int offset, Uint8List bytes) async {
    final req = http.Request('PUT', _uri('/scans/$scanId/files/${Uri.encodeComponent(name)}', {'offset': '$offset'}));
    req.headers.addAll(_headers(contentType: 'application/octet-stream'));
    req.bodyBytes = bytes;
    final res = await _send(req, timeout: const Duration(minutes: 2));
    final j = jsonDecode(res.body) as Map<String, dynamic>;
    return ChunkResult(received: (j['received'] as num).toInt(), complete: j['complete'] as bool? ?? false);
  }

  Future<ScanInfo> completeScan(String scanId) async => ScanInfo.fromJson(
      (await _json('POST', '/scans/$scanId/complete', timeout: const Duration(minutes: 5)) as Map).cast<String, dynamic>());

  Future<ScanInfo> scan(String scanId) async =>
      ScanInfo.fromJson((await _json('GET', '/scans/$scanId') as Map).cast<String, dynamic>());

  /// Abandons an unfinished upload on the server.
  Future<void> cancelScan(String scanId) async {
    await _json('POST', '/scans/$scanId/cancel');
  }

  void close() => _client.close();
}

/// `received` from a 409 `offset_mismatch` error, if present.
int? receivedFromError(ApiException e) {
  final d = e.detail;
  if (d is Map && d['received'] is num) return (d['received'] as num).toInt();
  return null;
}
