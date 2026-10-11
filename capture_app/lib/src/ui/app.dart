import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../state/auth_session.dart';
import '../upload/upload_queue.dart';
import 'login_screen.dart';
import 'spaces_screen.dart';

class CaptureApp extends StatelessWidget {
  const CaptureApp({super.key});

  @override
  Widget build(BuildContext context) {
    const seed = Color(0xFF2563EB);
    return MaterialApp(
      title: 'Spatial Digital Twin',
      debugShowCheckedModeBanner: false,
      theme: ThemeData(colorSchemeSeed: seed, useMaterial3: true),
      darkTheme: ThemeData(colorSchemeSeed: seed, brightness: Brightness.dark, useMaterial3: true),
      home: const _Root(),
    );
  }
}

/// Shows the login or the spaces list and nudges the upload queue whenever the app comes back to the foreground.
class _Root extends StatefulWidget {
  const _Root();

  @override
  State<_Root> createState() => _RootState();
}

class _RootState extends State<_Root> {
  late final AppLifecycleListener _lifecycle;

  @override
  void initState() {
    super.initState();
    _lifecycle = AppLifecycleListener(onResume: () => context.read<UploadQueue>().kick());
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final signedIn = context.select<AuthSession, bool>((a) => a.isSignedIn);
    return signedIn ? const SpacesScreen() : const LoginScreen();
  }
}
