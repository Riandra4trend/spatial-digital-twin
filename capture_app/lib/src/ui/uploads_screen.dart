import 'dart:async';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../capture/capture_store.dart';
import '../state/app_settings.dart';
import '../upload/upload_queue.dart';
import '../upload/upload_task.dart';
import '../util.dart';
import 'review_screen.dart';
import 'widgets/common.dart';

/// The persistent upload queue, server-side processing state and recordings that were never queued.
class UploadsScreen extends StatefulWidget {
  const UploadsScreen({super.key});

  @override
  State<UploadsScreen> createState() => _UploadsScreenState();
}

class _UploadsScreenState extends State<UploadsScreen> {
  Timer? _poll;
  List<CaptureMeta> _recoverable = const [];

  @override
  void initState() {
    super.initState();
    final queue = context.read<UploadQueue>();
    queue.kick();
    queue.refreshServerStatus();
    _poll = Timer.periodic(const Duration(seconds: 15), (_) => queue.refreshServerStatus());
    _loadRecoverable();
  }

  @override
  void dispose() {
    _poll?.cancel();
    super.dispose();
  }

  Future<void> _loadRecoverable() async {
    final store = context.read<CaptureStore>();
    final queue = context.read<UploadQueue>();
    final list = await store.recoverable({for (final t in queue.tasks) t.directory});
    if (mounted) setState(() => _recoverable = list);
  }

  Future<void> _remove(UploadTask t) async {
    final ok = await confirm(context,
        title: 'Remove this upload?',
        message: t.status == UploadStatus.done
            ? 'It is already on the server; this only removes it from the list.'
            : 'The recording will be deleted from this phone and the unfinished upload cancelled.',
        confirmLabel: 'Remove',
        destructive: t.status != UploadStatus.done);
    if (!ok || !mounted) return;
    await context.read<UploadQueue>().remove(t.id);
  }

  @override
  Widget build(BuildContext context) {
    final queue = context.watch<UploadQueue>();
    final settings = context.watch<AppSettings>();
    final tasks = queue.tasks.reversed.toList();
    return Scaffold(
      appBar: AppBar(
        title: const Text('Uploads'),
        actions: [
          if (tasks.any((t) => t.status == UploadStatus.done))
            TextButton(onPressed: queue.clearFinished, child: const Text('Clear finished')),
        ],
      ),
      body: RefreshIndicator(
        onRefresh: () async {
          queue.kick();
          await queue.refreshServerStatus();
          await _loadRecoverable();
        },
        child: ListView(
          padding: const EdgeInsets.all(12),
          children: [
            if (queue.authBlocked)
              const Card(
                child: ListTile(
                  leading: Icon(Icons.lock_clock_outlined),
                  title: Text('Sign in again to continue uploading'),
                ),
              ),
            if (_recoverable.isNotEmpty) ...[
              const Padding(
                padding: EdgeInsets.fromLTRB(4, 4, 4, 8),
                child: Text('Recordings not uploaded yet', style: TextStyle(fontWeight: FontWeight.w600)),
              ),
              for (final m in _recoverable)
                Card(
                  child: ListTile(
                    leading: const Icon(Icons.restore),
                    title: Text(m.spaceName),
                    subtitle: Text('Recorded ${'${m.startedAt.toLocal()}'.split('.').first}'),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () async {
                      await Navigator.of(context)
                          .push(MaterialPageRoute<void>(builder: (_) => ReviewScreen(meta: m)));
                      await _loadRecoverable();
                    },
                  ),
                ),
              const SizedBox(height: 8),
            ],
            if (tasks.isEmpty && _recoverable.isEmpty)
              const Padding(
                padding: EdgeInsets.only(top: 80),
                child: Center(child: Text('Nothing to upload.')),
              ),
            for (final t in tasks) _TaskCard(task: t, wifiOnly: settings.wifiOnly, onRemove: () => _remove(t)),
          ],
        ),
      ),
    );
  }
}

class _TaskCard extends StatelessWidget {
  const _TaskCard({required this.task, required this.wifiOnly, required this.onRemove});

  final UploadTask task;
  final bool wifiOnly;
  final VoidCallback onRemove;

  (String, Color?) _status(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return switch (task.status) {
      UploadStatus.pending => (
          task.nextAttemptAt != null && task.nextAttemptAt!.isAfter(DateTime.now())
              ? 'Retrying ${_relative(task.nextAttemptAt!)}'
              : 'Waiting',
          null
        ),
      UploadStatus.hashing => ('Preparing (checksums)…', null),
      UploadStatus.creating => ('Registering the scan…', null),
      UploadStatus.uploading => ('Uploading ${(task.progress * 100).toStringAsFixed(0)} %', scheme.primary),
      UploadStatus.completing => ('Verifying on the server…', scheme.primary),
      UploadStatus.waitingNetwork => (wifiOnly && !task.allowMobileData ? 'Waiting for Wi-Fi' : 'Waiting for a connection', null),
      UploadStatus.waitingAuth => ('Sign in to continue', scheme.error),
      UploadStatus.paused => ('Paused', null),
      UploadStatus.done => (_serverText(), scheme.tertiary),
      UploadStatus.failed => ('Failed', scheme.error),
    };
  }

  String _serverText() => switch (task.serverStatus) {
        'queued' => 'Uploaded · queued for processing',
        'processing' =>
          'Processing${task.serverStage != null ? ' (${task.serverStage})' : ''} ${(task.serverProgress * 100).round()} %',
        'review' => 'Ready for review in the web app',
        'failed' => 'Processing failed',
        'cancelled' => 'Cancelled on the server',
        'deleted' => 'Deleted on the server',
        _ => 'Uploaded',
      };

  static String _relative(DateTime t) {
    final s = t.difference(DateTime.now()).inSeconds;
    return s < 60 ? 'in $s s' : 'in ${(s / 60).ceil()} min';
  }

  @override
  Widget build(BuildContext context) {
    final queue = context.read<UploadQueue>();
    final (text, color) = _status(context);
    final active = task.status == UploadStatus.uploading ||
        task.status == UploadStatus.hashing ||
        task.status == UploadStatus.creating ||
        task.status == UploadStatus.completing;
    return Card(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 12, 8, 8),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Icon(task.kind == 'phone_capture' ? Icons.view_in_ar_outlined : Icons.videocam_outlined, size: 20),
                const SizedBox(width: 8),
                Expanded(child: Text(task.spaceName, style: Theme.of(context).textTheme.titleSmall)),
                Text(formatBytes(task.totalBytes), style: Theme.of(context).textTheme.bodySmall),
              ],
            ),
            const SizedBox(height: 4),
            Text(text, style: TextStyle(color: color, fontWeight: FontWeight.w500)),
            if (!task.isFinished)
              Padding(
                padding: const EdgeInsets.only(top: 6, right: 8),
                child: LinearProgressIndicator(
                    value: task.status == UploadStatus.hashing || task.status == UploadStatus.completing
                        ? null
                        : task.progress),
              ),
            if (task.status == UploadStatus.done && task.serverStatus == 'processing')
              Padding(
                padding: const EdgeInsets.only(top: 6, right: 8),
                child: LinearProgressIndicator(value: task.serverProgress),
              ),
            if (task.error != null && task.status != UploadStatus.done)
              Padding(
                padding: const EdgeInsets.only(top: 6),
                child: Text(task.error!, style: Theme.of(context).textTheme.bodySmall),
              ),
            if (task.status == UploadStatus.done && task.serverError != null)
              Padding(
                padding: const EdgeInsets.only(top: 6),
                child: Text(task.serverError!, style: Theme.of(context).textTheme.bodySmall),
              ),
            Text('Recorded ${'${task.createdAt.toLocal()}'.split('.').first}',
                style: Theme.of(context).textTheme.bodySmall),
            Wrap(
              spacing: 4,
              children: [
                if (task.status == UploadStatus.waitingNetwork && wifiOnly && !task.allowMobileData)
                  TextButton(onPressed: () => queue.allowMobileData(task.id), child: const Text('Use mobile data')),
                if (!task.isFinished && task.status != UploadStatus.paused && !active)
                  TextButton(onPressed: () => queue.retry(task.id), child: const Text('Retry now')),
                if (!task.isFinished && task.status != UploadStatus.paused)
                  TextButton(onPressed: () => queue.pause(task.id), child: const Text('Pause')),
                if (task.status == UploadStatus.paused)
                  TextButton(onPressed: () => queue.resume(task.id), child: const Text('Resume')),
                if (task.status == UploadStatus.failed)
                  TextButton(onPressed: () => queue.retry(task.id), child: const Text('Retry')),
                TextButton(onPressed: onRemove, child: const Text('Remove')),
              ],
            ),
          ],
        ),
      ),
    );
  }
}
