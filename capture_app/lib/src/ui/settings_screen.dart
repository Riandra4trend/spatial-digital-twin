import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../capture/capture_store.dart';
import '../state/app_settings.dart';
import '../state/auth_session.dart';
import '../upload/upload_queue.dart';
import '../util.dart';
import 'widgets/common.dart';

class SettingsScreen extends StatefulWidget {
  const SettingsScreen({super.key});

  @override
  State<SettingsScreen> createState() => _SettingsScreenState();
}

class _SettingsScreenState extends State<SettingsScreen> {
  int? _used;

  @override
  void initState() {
    super.initState();
    _measure();
  }

  Future<void> _measure() async {
    final used = await context.read<CaptureStore>().usedBytes();
    if (mounted) setState(() => _used = used);
  }

  Future<void> _signOut() async {
    final queue = context.read<UploadQueue>();
    final auth = context.read<AuthSession>();
    final pending = queue.activeCount;
    final ok = await confirm(context,
        title: 'Sign out?',
        message: pending > 0
            ? '$pending upload${pending == 1 ? '' : 's'} will pause and continue after you sign in again.'
            : 'You can sign in again at any time.',
        confirmLabel: 'Sign out');
    if (!ok) return;
    queue.onSignedOut();
    await auth.signOut();
    if (mounted) Navigator.of(context).popUntil((r) => r.isFirst);
  }

  @override
  Widget build(BuildContext context) {
    final settings = context.watch<AppSettings>();
    final auth = context.watch<AuthSession>();
    final user = auth.user;
    return Scaffold(
      appBar: AppBar(title: const Text('Settings')),
      body: ListView(
        children: [
          if (user != null)
            ListTile(
              leading: const CircleAvatar(child: Icon(Icons.person_outline)),
              title: Text(user.name.isEmpty ? user.email : user.name),
              subtitle: Text('${user.email} · ${user.role}\n${auth.serverUrl ?? ''}'),
              isThreeLine: true,
            ),
          const Divider(),
          SwitchListTile(
            value: settings.wifiOnly,
            onChanged: (v) => settings.wifiOnly = v,
            title: const Text('Upload on Wi-Fi only'),
            subtitle: const Text('Walkthroughs are 0.5–2 GB. You can still allow mobile data per upload.'),
          ),
          SwitchListTile(
            value: settings.deleteAfterUpload,
            onChanged: (v) => settings.deleteAfterUpload = v,
            title: const Text('Delete recordings after upload'),
            subtitle: const Text('Recommended: keeps storage free and private data off the phone.'),
          ),
          SwitchListTile(
            value: settings.recordDepth,
            onChanged: (v) => settings.recordDepth = v,
            title: const Text('Record depth (LiDAR / ARCore)'),
            subtitle: const Text('Improves dimensions; adds ~1 MB per second of recording.'),
          ),
          const Divider(),
          ListTile(
            leading: const Icon(Icons.sd_storage_outlined),
            title: const Text('Recordings on this phone'),
            subtitle: Text(_used == null ? 'Measuring…' : formatBytes(_used!)),
            trailing: TextButton(
              onPressed: () async {
                await context.read<UploadQueue>().clearFinished();
                await _measure();
              },
              child: const Text('Clear uploaded'),
            ),
          ),
          ListTile(
            leading: const Icon(Icons.info_outline),
            title: const Text('About'),
            subtitle: const Text('Spatial Digital Twin capture $appVersion'),
            onTap: () => showLicensePage(
                context: context, applicationName: 'Spatial Digital Twin capture', applicationVersion: appVersion),
          ),
          const Divider(),
          ListTile(
            leading: Icon(Icons.logout, color: Theme.of(context).colorScheme.error),
            title: Text('Sign out', style: TextStyle(color: Theme.of(context).colorScheme.error)),
            onTap: _signOut,
          ),
        ],
      ),
    );
  }
}
