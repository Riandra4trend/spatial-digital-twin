import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../api/api_client.dart';
import '../api/models.dart';

/// Signed-in user, server address and token. The token lives in the OS keystore (Keychain / Android Keystore);
/// the server address and the user profile in shared preferences.
class AuthSession extends ChangeNotifier {
  AuthSession({required this.api, required this._prefs, FlutterSecureStorage? secure})
      : _secure = secure ?? const FlutterSecureStorage();

  static const _kServer = 'auth.server';
  static const _kUser = 'auth.user';
  static const _kEmail = 'auth.last_email';
  static const _kToken = 'auth.token';
  static const _kExpires = 'auth.expires';

  final ApiClient api;
  final SharedPreferences _prefs;
  final FlutterSecureStorage _secure;

  String? _server;
  User? _user;
  String? _token;
  DateTime? _expiresAt;
  bool _expired = false;

  String? get serverUrl => _server;
  User? get user => _user;
  String? get lastEmail => _prefs.getString(_kEmail);
  bool get isSignedIn => _token != null && _user != null;

  /// True when the last session ended because the token expired (show a hint on the login screen).
  bool get sessionExpired => _expired;

  Future<void> restore() async {
    _server = _prefs.getString(_kServer);
    final userJson = _prefs.getString(_kUser);
    if (userJson != null) {
      try {
        _user = User.fromJson((jsonDecode(userJson) as Map).cast<String, dynamic>());
      } on Object {
        _user = null;
      }
    }
    try {
      _token = await _secure.read(key: _kToken).timeout(const Duration(seconds: 10));
      _expiresAt = DateTime.tryParse(await _secure.read(key: _kExpires).timeout(const Duration(seconds: 10)) ?? '');
    } on Object catch (e) {
      // Keystore reset (e.g. restored backup on a new phone): sign in again.
      debugPrint('secure storage unavailable: $e');
      _token = null;
    }
    if (_expiresAt != null && _expiresAt!.isBefore(DateTime.now().add(const Duration(minutes: 5)))) {
      _token = null;
      _expired = true;
    }
    api
      ..baseUrl = _server
      ..token = _token;
    notifyListeners();
  }

  /// Normalises the server address, signs in and persists the session.
  Future<void> signIn({required String server, required String email, required String password}) async {
    final origin = normalizeServerUrl(server);
    api
      ..baseUrl = origin
      ..token = null;
    final result = await api.login(email, password);
    api.token = result.token;
    _server = origin;
    _user = result.user;
    _token = result.token;
    _expiresAt = result.expiresAt;
    _expired = false;
    await _prefs.setString(_kServer, origin);
    await _prefs.setString(_kEmail, email.trim());
    await _prefs.setString(_kUser, jsonEncode(result.user.toJson()));
    try {
      await _secure.write(key: _kToken, value: result.token);
      await _secure.write(key: _kExpires, value: result.expiresAt.toIso8601String());
    } on Object catch (e) {
      debugPrint('could not store the token securely: $e'); // the session still works until the app closes
    }
    notifyListeners();
  }

  Future<void> signOut() async {
    _token = null;
    _expiresAt = null;
    api.token = null;
    try {
      await _secure.delete(key: _kToken);
      await _secure.delete(key: _kExpires);
    } on Object {
      // nothing stored
    }
    notifyListeners();
  }

  /// The server rejected the token (expired or revoked).
  void handleUnauthorized() {
    if (_token == null) return;
    _expired = true;
    signOut();
  }
}
