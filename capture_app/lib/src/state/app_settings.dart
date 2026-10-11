import 'package:flutter/foundation.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// User preferences (stored in shared preferences).
class AppSettings extends ChangeNotifier {
  AppSettings(this._prefs)
      : _wifiOnly = _prefs.getBool(_kWifiOnly) ?? true,
        _deleteAfterUpload = _prefs.getBool(_kDelete) ?? true,
        _recordDepth = _prefs.getBool(_kDepth) ?? true;

  static const _kWifiOnly = 'settings.wifi_only';
  static const _kDelete = 'settings.delete_after_upload';
  static const _kDepth = 'settings.record_depth';

  final SharedPreferences _prefs;
  bool _wifiOnly;
  bool _deleteAfterUpload;
  bool _recordDepth;

  /// Walkthrough videos are 0.5–2 GB: upload on Wi-Fi unless the user allows mobile data.
  bool get wifiOnly => _wifiOnly;

  /// Delete the local copy once the server has the scan (privacy + storage).
  bool get deleteAfterUpload => _deleteAfterUpload;

  /// Record LiDAR / ARCore depth when the device has it.
  bool get recordDepth => _recordDepth;

  set wifiOnly(bool v) => _update(() => _wifiOnly = v, _kWifiOnly, v);
  set deleteAfterUpload(bool v) => _update(() => _deleteAfterUpload = v, _kDelete, v);
  set recordDepth(bool v) => _update(() => _recordDepth = v, _kDepth, v);

  void _update(void Function() apply, String key, bool value) {
    apply();
    _prefs.setBool(key, value);
    notifyListeners();
  }
}
