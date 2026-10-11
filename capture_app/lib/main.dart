import 'dart:io';

import 'package:connectivity_plus/connectivity_plus.dart';
import 'package:flutter/material.dart';
import 'package:path_provider/path_provider.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'src/api/api_client.dart';
import 'src/capture/capture_store.dart';
import 'src/state/app_settings.dart';
import 'src/state/auth_session.dart';
import 'src/ui/app.dart';
import 'src/upload/upload_queue.dart';

/// Wi-Fi / Ethernet count as unmetered; everything else (mobile, VPN, unknown) as metered.
Future<NetworkKind> probeNetwork() async {
  final r = await Connectivity().checkConnectivity();
  if (r.contains(ConnectivityResult.wifi) || r.contains(ConnectivityResult.ethernet)) return NetworkKind.wifi;
  if (r.isEmpty || r.every((c) => c == ConnectivityResult.none)) return NetworkKind.none;
  return NetworkKind.mobile;
}

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final prefs = await SharedPreferences.getInstance();
  final support = await getApplicationSupportDirectory();
  final api = ApiClient();
  final settings = AppSettings(prefs);
  final auth = AuthSession(api: api, prefs: prefs);
  await auth.restore();
  final store = await CaptureStore.open();
  final queue = UploadQueue(
    api: api,
    storeFile: File('${support.path}/uploads.json'),
    network: probeNetwork,
    wifiOnly: () => settings.wifiOnly,
    deleteAfterUpload: () => settings.deleteAfterUpload,
  );
  await queue.load();

  api.onUnauthorized = () {
    queue.onSignedOut();
    auth.handleUnauthorized();
  };
  var wasSignedIn = auth.isSignedIn;
  auth.addListener(() {
    if (auth.isSignedIn && !wasSignedIn) queue.onSignedIn();
    if (!auth.isSignedIn) queue.onSignedOut();
    wasSignedIn = auth.isSignedIn;
  });
  settings.addListener(queue.kick); // e.g. Wi-Fi only switched off
  Connectivity().onConnectivityChanged.listen((_) => queue.kick());

  runApp(MultiProvider(
    providers: [
      Provider<ApiClient>.value(value: api),
      Provider<CaptureStore>.value(value: store),
      ChangeNotifierProvider<AppSettings>.value(value: settings),
      ChangeNotifierProvider<AuthSession>.value(value: auth),
      ChangeNotifierProvider<UploadQueue>.value(value: queue),
    ],
    child: const CaptureApp(),
  ));

  if (auth.isSignedIn) {
    queue.onSignedIn();
  } else {
    queue.onSignedOut();
  }
}
