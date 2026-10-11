import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../capture/bundle.dart';
import '../capture/capture_store.dart';
import '../capture/guidance.dart';
import '../capture/scale_reference.dart';
import '../upload/upload_queue.dart';
import '../upload/upload_task.dart';
import '../util.dart';
import 'uploads_screen.dart';
import 'widgets/common.dart';
import 'widgets/coverage_map.dart';

/// Capture summary and the upload decision. Also used to recover recordings that were never queued.
class ReviewScreen extends StatefulWidget {
  const ReviewScreen({super.key, required this.meta, this.engine});

  final CaptureMeta meta;

  /// Live guidance state (null for recovered captures and plain videos).
  final GuidanceEngine? engine;

  @override
  State<ReviewScreen> createState() => _ReviewScreenState();
}

class _ReviewScreenState extends State<ReviewScreen> {
  bool _busy = false;
  double? _progress;
  String? _error;

  CaptureMeta get meta => widget.meta;

  Future<void> _upload() async {
    final coverage = (meta.coverage?['coverage_ratio'] as num?)?.toDouble();
    if (meta.warnings.length >= 3 || (coverage != null && coverage < 0.5)) {
      final go = await confirm(context,
          title: 'Upload anyway?',
          message: 'This walkthrough has quality issues. The twin may be incomplete or less accurate; '
              're-recording usually takes only a few minutes.',
          confirmLabel: 'Upload');
      if (!go) return;
    }
    if (!mounted) return;
    final queue = context.read<UploadQueue>();
    setState(() {
      _busy = true;
      _error = null;
      _progress = null;
    });
    try {
      final bundle = await packageCapture(meta, onProgress: (p) {
        if (mounted) setState(() => _progress = p);
      });
      final task = UploadTask.fromBundle(id: newId(), spaceId: meta.spaceId, spaceName: meta.spaceName, bundle: bundle);
      await queue.add(task);
      if (!mounted) return;
      await Navigator.of(context).pushAndRemoveUntil(
        MaterialPageRoute<void>(builder: (_) => const UploadsScreen()),
        (route) => route.isFirst,
      );
    } on BundleException catch (e) {
      if (mounted) setState(() => _error = e.message);
    } on Object catch (e) {
      if (mounted) setState(() => _error = 'Could not prepare the upload: $e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _discard() async {
    final ok = await confirm(context,
        title: 'Discard this recording?',
        message: 'The files will be deleted from this phone.',
        confirmLabel: 'Discard',
        destructive: true);
    if (!ok) return;
    await CaptureStore.discard(meta.directory);
    if (mounted) Navigator.of(context).popUntil((route) => route.isFirst);
  }

  @override
  Widget build(BuildContext context) {
    final rec = meta.recordingResult;
    final cov = meta.coverage ?? const <String, dynamic>{};
    final q = meta.quality ?? const <String, dynamic>{};
    final scale = ScaleReference.fromJson(meta.scaleReference);
    final engine = widget.engine;
    return PopScope(
      canPop: !_busy,
      child: Scaffold(
        appBar: AppBar(title: const Text('Review capture'), automaticallyImplyLeading: !_busy),
        body: ListView(
          padding: const EdgeInsets.all(16),
          children: [
            Card(
              child: Padding(
                padding: const EdgeInsets.all(16),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(meta.spaceName, style: Theme.of(context).textTheme.titleMedium),
                    const SizedBox(height: 8),
                    InfoRow('Type', meta.kind == 'phone_capture' ? 'AR walkthrough' : 'Plain video'),
                    InfoRow('Recorded', '${meta.startedAt.toLocal()}'.split('.').first),
                    if (rec != null) ...[
                      InfoRow('Duration', formatSeconds(rec.durationS)),
                      InfoRow('Video', '${rec.width}×${rec.height} · ${rec.frames} frames · ${rec.fps.toStringAsFixed(0)} fps'),
                      InfoRow('Depth', rec.hasDepth ? '${rec.depthFrames} maps (${rec.depthSource})' : 'none'),
                    ],
                    if (cov.isNotEmpty) ...[
                      InfoRow('Coverage',
                          '${((cov['coverage_ratio'] as num? ?? 0) * 100).round()} % of ${(cov['explored_extent_m2'] as num? ?? 0).toStringAsFixed(0)} m²'),
                      InfoRow('Loops', '${cov['loops'] ?? 0}'),
                    ],
                    if (q.isNotEmpty) ...[
                      InfoRow('Average speed', '${(q['avg_speed_mps'] as num? ?? 0).toStringAsFixed(2)} m/s'),
                      InfoRow('Fast motion', '${q['fast_motion_events'] ?? 0} times'),
                      InfoRow('Tracking limited', '${q['tracking_limited_s'] ?? 0} s'),
                    ],
                    InfoRow('Scale reference', scale?.summary ?? 'automatic'),
                  ],
                ),
              ),
            ),
            if (engine != null && engine.grid.cells.isNotEmpty) ...[
              const SizedBox(height: 8),
              Center(child: CoverageMap(engine: engine, revision: 0, size: 240)),
              const SizedBox(height: 4),
              const Text('Green: seen from two viewpoints · red: seen once · orange: corners not viewed up close',
                  textAlign: TextAlign.center, style: TextStyle(fontSize: 12)),
            ],
            if (meta.warnings.isNotEmpty) ...[
              const SizedBox(height: 8),
              Card(
                color: Theme.of(context).colorScheme.tertiaryContainer,
                child: Column(
                  children: [
                    for (final w in meta.warnings)
                      ListTile(dense: true, leading: const Icon(Icons.warning_amber_rounded), title: Text(w)),
                  ],
                ),
              ),
            ],
            if (_error != null)
              Padding(
                padding: const EdgeInsets.only(top: 12),
                child: Text(_error!, style: TextStyle(color: Theme.of(context).colorScheme.error)),
              ),
            if (_busy)
              Padding(
                padding: const EdgeInsets.only(top: 16),
                child: Column(
                  children: [
                    LinearProgressIndicator(value: _progress),
                    const SizedBox(height: 6),
                    const Text('Packaging the capture…'),
                  ],
                ),
              ),
          ],
        ),
        bottomNavigationBar: SafeArea(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Row(
              children: [
                Expanded(
                  child: OutlinedButton.icon(
                    onPressed: _busy ? null : _discard,
                    icon: const Icon(Icons.delete_outline),
                    label: const Text('Discard'),
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: FilledButton.icon(
                    onPressed: _busy ? null : _upload,
                    icon: const Icon(Icons.cloud_upload_outlined),
                    label: const Text('Upload'),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
