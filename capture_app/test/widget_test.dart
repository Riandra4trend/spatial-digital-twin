import 'dart:convert';
import 'dart:io';

import 'package:capture_app/src/api/api_client.dart';
import 'package:capture_app/src/api/models.dart';
import 'package:capture_app/src/capture/capture_store.dart';
import 'package:capture_app/src/state/app_settings.dart';
import 'package:capture_app/src/state/auth_session.dart';
import 'package:capture_app/src/ui/app.dart';
import 'package:capture_app/src/ui/capture_setup_screen.dart';
import 'package:capture_app/src/ui/uploads_screen.dart';
import 'package:capture_app/src/upload/upload_queue.dart';
import 'package:capture_app/src/upload/upload_task.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

const _user = {
  'id': 'u1',
  'org_id': 'o1',
  'email': 'tech@demo.local',
  'name': 'Tia Technician',
  'role': 'technician',
  'is_active': true,
  'created_at': '2026-10-01T00:00:00Z',
};

http.Response _json(Object body, [int status = 200]) =>
    http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json'});

class Harness {
  Harness(this.api, this.settings, this.auth, this.queue, this.store);

  final ApiClient api;
  final AppSettings settings;
  final AuthSession auth;
  final UploadQueue queue;
  final CaptureStore store;

  static Future<Harness> create(Directory tmp, MockClient client) async {
    SharedPreferences.setMockInitialValues({});
    FlutterSecureStorage.setMockInitialValues({});
    // A phone without ARCore: the AR plugin answers, but AR is unsupported.
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(const MethodChannel('sdt_ar_capture'), (call) async {
      if (call.method == 'capabilities') {
        return {
          'platform': 'android',
          'ar_supported': false,
          'has_lidar': false,
          'has_depth_api': false,
          'model': 'Test phone',
          'os': 'Android 16',
          'unsupported_reason': 'ARCore is not supported on this device (UNSUPPORTED_DEVICE_NOT_CAPABLE).',
        };
      }
      return null;
    });
    final prefs = await SharedPreferences.getInstance();
    final api = ApiClient(client: client);
    final settings = AppSettings(prefs);
    final auth = AuthSession(api: api, prefs: prefs);
    final queue = UploadQueue(
        api: api, storeFile: File('${tmp.path}/uploads.json'), network: () async => NetworkKind.wifi)
      ..onSignedOut();
    return Harness(api, settings, auth, queue, CaptureStore(Directory('${tmp.path}/captures')..createSync()));
  }

  Widget wrap(Widget child) => MultiProvider(
        providers: [
          Provider<ApiClient>.value(value: api),
          Provider<CaptureStore>.value(value: store),
          ChangeNotifierProvider<AppSettings>.value(value: settings),
          ChangeNotifierProvider<AuthSession>.value(value: auth),
          ChangeNotifierProvider<UploadQueue>.value(value: queue),
        ],
        child: child,
      );
}

void tallScreen(WidgetTester tester) {
  tester.view.physicalSize = const Size(900, 3200);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.reset);
}

void main() {
  late Directory tmp;
  setUp(() => tmp = Directory.systemTemp.createTempSync('sdt-widget-'));
  tearDown(() => tmp.deleteSync(recursive: true));

  testWidgets('sign in, then pick a space', (tester) async {
    final client = MockClient((req) async {
      switch (req.url.path) {
        case '/api/v1/auth/login':
          final body = jsonDecode(req.body) as Map;
          if (body['password'] != 'demo12345') return _json({'detail': 'invalid email or password'}, 401);
          return _json({'access_token': 'tok', 'token_type': 'bearer', 'expires_at': '2099-01-01T00:00:00Z', 'user': _user});
        case '/api/v1/spaces':
          expect(req.headers['Authorization'], 'Bearer tok');
          return _json([
            {'id': 's1', 'name': 'Kopi Senja – Kemang', 'type': 'cafe', 'address': 'Jakarta', 'is_private_home': false},
            {'id': 's2', 'name': 'Grand Ballroom', 'type': 'event', 'address': null, 'is_private_home': false},
          ]);
      }
      return _json({'detail': 'Not Found'}, 404);
    });
    final h = await tester.runAsync(() => Harness.create(tmp, client));
    await tester.pumpWidget(h!.wrap(const CaptureApp()));
    await tester.pumpAndSettle();

    expect(find.text('Walkthrough capture'), findsOneWidget);
    await tester.tap(find.text('Sign in'));
    await tester.pump();
    expect(find.text('Enter your email address'), findsOneWidget); // validation before any request

    await tester.enterText(find.widgetWithText(TextFormField, 'Server'), 'twin.example.com/api/v1');
    await tester.enterText(find.widgetWithText(TextFormField, 'Email'), 'tech@demo.local');
    await tester.enterText(find.widgetWithText(TextFormField, 'Password'), 'wrong');
    await tester.tap(find.text('Sign in'));
    await tester.pumpAndSettle();
    expect(find.text('Wrong email or password.'), findsOneWidget);

    await tester.enterText(find.widgetWithText(TextFormField, 'Password'), 'demo12345');
    await tester.tap(find.text('Sign in'));
    await tester.pumpAndSettle();
    expect(h.auth.isSignedIn, isTrue);
    expect(h.auth.serverUrl, 'https://twin.example.com');
    expect(find.text('Choose a space'), findsOneWidget);
    expect(find.text('Kopi Senja – Kemang'), findsOneWidget);
    expect(find.text('Grand Ballroom'), findsOneWidget);

    await tester.enterText(find.byType(TextField).first, 'ballroom');
    await tester.pump();
    expect(find.text('Kopi Senja – Kemang'), findsNothing);
    h.queue.dispose();
  });

  testWidgets('recording cannot start before consent is confirmed', (tester) async {
    tallScreen(tester);
    final h = await tester.runAsync(() => Harness.create(tmp, MockClient((_) async => _json({}, 404))));
    const space = Space(id: 's1', name: 'Private flat', type: 'other', isPrivateHome: true);
    await tester.pumpWidget(h!.wrap(const MaterialApp(home: CaptureSetupScreen(space: space))));
    await tester.pumpAndSettle();

    // No AR plugin in tests → plain video is preselected and AR is disabled.
    expect(find.text('Confirm consent to start'), findsOneWidget);
    FilledButton start() => tester.widget<FilledButton>(find.byWidgetPredicate((w) => w is FilledButton));
    expect(start().onPressed, isNull);

    await tester.tap(find.text('The owner of this space agreed to this scan'));
    await tester.tap(find.text('People present were told; I avoid filming them'));
    await tester.pump();
    expect(start().onPressed, isNull, reason: 'private homes need the extra acknowledgement');

    await tester.tap(find.text('Private home: I will not film documents, screens or photos'));
    await tester.pump();
    expect(find.text('Start'), findsOneWidget);
    expect(start().onPressed, isNotNull);
    h.queue.dispose();
  });

  testWidgets('uploads screen shows queue and server states', (tester) async {
    tallScreen(tester);
    final h = await tester.runAsync(() => Harness.create(tmp, MockClient((_) async => _json({}, 404))));
    UploadTask task(String id, UploadStatus status, {String? error, String? server, double progress = 0}) => UploadTask(
          id: id,
          spaceId: 's1',
          spaceName: 'Space $id',
          kind: 'phone_capture',
          directory: '${tmp.path}/$id',
          files: [UploadFile(name: 'video.mp4', path: '${tmp.path}/$id/video.mp4', size: 1000, received: 400)],
          createdAt: DateTime(2026, 10, 5, 9),
          status: status,
          error: error,
          serverStatus: server,
          serverProgress: progress,
        );
    await tester.runAsync(() async {
      await h!.queue.add(task('a', UploadStatus.waitingNetwork));
      await h.queue.add(task('b', UploadStatus.failed, error: 'invalid manifest'));
      await h.queue.add(task('c', UploadStatus.done, server: 'processing', progress: 0.4));
      await h.queue.add(task('d', UploadStatus.paused));
    });
    h!.settings.wifiOnly = true;
    await tester.pumpWidget(h.wrap(const MaterialApp(home: UploadsScreen())));
    await tester.pump(const Duration(milliseconds: 100));

    expect(find.text('Waiting for Wi-Fi'), findsOneWidget);
    expect(find.text('Use mobile data'), findsOneWidget);
    expect(find.text('Failed'), findsOneWidget);
    expect(find.text('invalid manifest'), findsOneWidget);
    expect(find.textContaining('Processing'), findsOneWidget);
    expect(find.text('Paused'), findsOneWidget);
    expect(find.text('Resume'), findsOneWidget);
    expect(find.text('Clear finished'), findsOneWidget);
    h.queue.dispose();
    await tester.pumpWidget(const SizedBox());
  });
}
