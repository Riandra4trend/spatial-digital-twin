import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';
import 'package:sdt_ar_capture/sdt_ar_capture.dart';

import '../api/models.dart';
import '../capture/capture_store.dart';
import '../capture/guidance.dart';
import '../capture/scale_reference.dart';
import '../state/app_settings.dart';
import '../state/auth_session.dart';
import '../util.dart';
import 'review_screen.dart';
import 'widgets/common.dart';
import 'widgets/coverage_map.dart';

enum _Phase { preview, recording, finishing }

/// AR walkthrough recording with live guidance (DT-FR-01/02) and the tape-measure scale reference (DT-FR-03).
class ArCaptureScreen extends StatefulWidget {
  const ArCaptureScreen({
    super.key,
    required this.space,
    required this.capabilities,
    this.tapeMeasure = false,
    this.scaleReference,
    this.notes = '',
  });

  final Space space;
  final ArCapabilities capabilities;
  final bool tapeMeasure;
  final ScaleReference? scaleReference;
  final String notes;

  @override
  State<ArCaptureScreen> createState() => _ArCaptureScreenState();
}

class _ArCaptureScreenState extends State<ArCaptureScreen> {
  final ArCapture _ar = ArCapture.instance;
  StreamSubscription<ArMessage>? _sub;
  GuidanceEngine _engine = GuidanceEngine();
  GuidanceSnapshot? _snap;
  ArTelemetry? _last;
  int _revision = 0;
  _Phase _phase = _Phase.preview;
  bool _sessionReady = false;
  String? _fatal;
  String? _notice;
  CaptureMeta? _meta;
  ScaleReference? _scale;
  bool _measuring = false;
  List<double>? _p1;
  bool _stopping = false;
  bool _slowDownShown = false;
  late final bool _depth;

  @override
  void initState() {
    super.initState();
    _scale = widget.scaleReference;
    _depth = context.read<AppSettings>().recordDepth && widget.capabilities.hasDepthApi;
    SystemChrome.setPreferredOrientations([DeviceOrientation.portraitUp]);
    _sub = _ar.messages.listen(_onMessage, onError: (Object e) {
      if (mounted) setState(() => _notice = 'AR error: $e');
    });
    // Start after the first frame so the native preview exists.
    WidgetsBinding.instance.addPostFrameCallback((_) => _startSession());
  }

  @override
  void dispose() {
    _sub?.cancel();
    if (_phase == _Phase.recording) _ar.cancelRecording();
    _ar.stopSession();
    SystemChrome.setPreferredOrientations(const []);
    super.dispose();
  }

  Future<void> _startSession() async {
    try {
      await _ar.startSession(depth: _depth);
      if (mounted) setState(() => _sessionReady = true);
    } on PlatformException catch (e) {
      if (mounted) setState(() => _fatal = e.message ?? e.code);
    } on MissingPluginException {
      if (mounted) setState(() => _fatal = 'AR capture is not available in this build.');
    }
  }

  void _onMessage(ArMessage m) {
    if (!mounted) return;
    switch (m) {
      case final ArTelemetry t:
        _last = t;
        if (_phase == _Phase.recording && t.recording) {
          _engine.update(t);
          final snap = _engine.snapshot();
          _snap = snap;
          _revision++;
          _hapticFor(snap);
          if (snap.forcedStop != null && !_stopping) unawaited(_stop(forced: snap.forcedStop));
        }
        setState(() {});
      case final ArSessionEvent e:
        switch (e.type) {
          case 'interrupted':
            if (e.autoStopped && _phase == _Phase.recording) {
              unawaited(_stop(reason: e.message));
            } else {
              setState(() => _notice = e.message ?? 'The camera was interrupted.');
            }
          case 'interruption_ended':
            setState(() => _notice = _phase == _Phase.recording
                ? 'Camera back — point at an area you already scanned to re-localise.'
                : null);
          case 'recording_failed':
            unawaited(_recordingFailed(e.message ?? 'The recording failed.'));
          case 'error':
            setState(() => _notice = e.message ?? 'AR error');
        }
    }
  }

  void _hapticFor(GuidanceSnapshot snap) {
    final slow = snap.prompts.any((p) => p.kind == PromptKind.slowDown);
    if (slow && !_slowDownShown) HapticFeedback.heavyImpact();
    _slowDownShown = slow;
  }

  Future<void> _startRecording() async {
    final user = context.read<AuthSession>().user;
    final store = context.read<CaptureStore>();
    if (user == null) return;
    final dir = await store.newCaptureDirectory();
    final meta = CaptureMeta(
      directory: dir.path,
      spaceId: widget.space.id,
      spaceName: widget.space.name,
      kind: 'phone_capture',
      startedAt: DateTime.now(),
      capturedBy: user.id,
      scaleReference: _scale?.toJson(),
      notes: widget.notes,
      device: Map<String, dynamic>.from(widget.capabilities.toMap()),
    );
    try {
      await CaptureStore.writeMeta(meta);
      await _ar.startRecording(directory: dir.path, depth: _depth);
      unawaited(HapticFeedback.mediumImpact());
      if (!mounted) return;
      setState(() {
        _meta = meta;
        _engine = GuidanceEngine();
        _snap = null;
        _notice = null;
        _phase = _Phase.recording;
      });
    } on Object catch (e) {
      await CaptureStore.discard(dir.path);
      if (!mounted) return;
      await showMessage(context,
          title: 'Could not start recording', message: e is PlatformException ? (e.message ?? e.code) : '$e');
    }
  }

  Future<void> _stop({ForcedStop? forced, String? reason}) async {
    if (_phase != _Phase.recording || _stopping) return;
    _stopping = true;
    setState(() => _phase = _Phase.finishing);
    try {
      final result = await _ar.stopRecording();
      final meta = _meta!;
      meta
        ..recording = Map<String, dynamic>.from(result.toMap())
        ..coverage = _engine.coverageJson()
        ..quality = _engine.qualityJson()
        ..scaleReference = _scale?.toJson()
        ..warnings = [
          if (forced == ForcedStop.timeLimit) 'Stopped at the 20-minute limit.',
          if (forced == ForcedStop.overheating) 'Stopped because the phone overheated.',
          if (forced == ForcedStop.storageFull) 'Stopped because storage was almost full.',
          ?reason,
          if (result.depthDisabledReason != null) 'Depth was not recorded: ${result.depthDisabledReason}.',
          ..._engine.reviewWarnings(),
        ];
      await CaptureStore.writeMeta(meta);
      if (!mounted) return;
      await Navigator.of(context).pushReplacement(
          MaterialPageRoute<void>(builder: (_) => ReviewScreen(meta: meta, engine: _engine)));
    } on PlatformException catch (e) {
      if (_meta != null) await CaptureStore.discard(_meta!.directory);
      if (!mounted) return;
      setState(() {
        _phase = _Phase.preview;
        _meta = null;
      });
      await showMessage(context, title: 'Recording not saved', message: e.message ?? e.code);
    } finally {
      _stopping = false;
    }
  }

  Future<void> _recordingFailed(String message) async {
    if (_phase == _Phase.preview) return;
    try {
      await _ar.cancelRecording();
    } on PlatformException {
      // already gone
    }
    if (_meta != null) await CaptureStore.discard(_meta!.directory);
    if (!mounted) return;
    setState(() {
      _phase = _Phase.preview;
      _meta = null;
    });
    await showMessage(context, title: 'Recording stopped', message: message);
  }

  Future<void> _cancel() async {
    if (_phase == _Phase.finishing) return;
    if (_phase == _Phase.recording) {
      final ok = await confirm(context,
          title: 'Discard this recording?',
          message: 'Everything recorded so far will be deleted.',
          confirmLabel: 'Discard',
          destructive: true);
      if (!ok) return;
      try {
        await _ar.cancelRecording();
      } on PlatformException {
        // nothing to cancel
      }
      if (_meta != null) await CaptureStore.discard(_meta!.directory);
      _phase = _Phase.preview;
    }
    if (mounted) Navigator.of(context).pop();
  }

  // ------------------------------------------------------------------ tape measure

  Future<void> _markPoint() async {
    final p = await _ar.hitTest(0.5, 0.5);
    if (!mounted) return;
    if (p == null) {
      snack(context, 'Nothing found at the cross — aim at a textured surface and move the phone a little.');
      return;
    }
    unawaited(HapticFeedback.selectionClick());
    await _ar.addMarker(p);
    if (_p1 == null) {
      setState(() => _p1 = p);
      return;
    }
    final p1 = _p1!;
    setState(() => _p1 = null);
    await _askDistance(p1, p);
  }

  Future<void> _askDistance(List<double> p1, List<double> p2) async {
    final arDistance = DistanceReference(p1: p1, p2: p2, meters: 0).arDistance;
    final value = TextEditingController(text: arDistance.toStringAsFixed(2));
    final label = TextEditingController();
    final saved = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Tape-measured distance'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text('The phone measured ${arDistance.toStringAsFixed(2)} m between the two points. '
                'Enter the distance you measured with a tape.'),
            TextField(
              controller: value,
              autofocus: true,
              keyboardType: const TextInputType.numberWithOptions(decimal: true),
              decoration: const InputDecoration(labelText: 'Distance (m)'),
            ),
            TextField(controller: label, decoration: const InputDecoration(labelText: 'What is it? (e.g. counter)')),
          ],
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(context, false), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(context, true), child: const Text('Save')),
        ],
      ),
    );
    final meters = double.tryParse(value.text.replaceAll(',', '.')) ?? 0;
    final text = label.text.trim();
    value.dispose();
    label.dispose();
    if (saved != true || !mounted) {
      await _ar.clearMarkers();
      return;
    }
    final ref = DistanceReference(p1: p1, p2: p2, meters: meters, label: text);
    final problems = ref.validate();
    if (problems.isNotEmpty) {
      final hard = !(meters > 0.1 && meters < 100) || ref.arDistance < 0.1;
      if (hard) {
        await showMessage(context, title: 'Reference not saved', message: problems.join('\n'));
        await _ar.clearMarkers();
        return;
      }
      final keep = await confirm(context, title: 'Check the reference', message: problems.join('\n'), confirmLabel: 'Keep it');
      if (!keep) {
        await _ar.clearMarkers();
        return;
      }
    }
    if (!mounted) return;
    setState(() {
      _scale = ref;
      _measuring = false;
    });
    final meta = _meta;
    if (meta != null) {
      meta.scaleReference = ref.toJson();
      await CaptureStore.writeMeta(meta);
    }
    if (mounted) snack(context, 'Scale reference saved: ${ref.summary}');
  }

  // ------------------------------------------------------------------ UI

  String? _previewText() {
    final t = _last;
    if (_fatal != null) return null;
    if (!_sessionReady || t == null) return 'Starting the camera…';
    if (!t.isNormal) {
      return switch (t.trackingReason) {
        'relocalizing' => 'Point at an area you already saw',
        'excessive_motion' => 'Move slower',
        'insufficient_features' => 'Point at a textured area',
        'insufficient_light' => 'Turn on more lights',
        _ => 'Move the phone slowly to start tracking',
      };
    }
    return 'Ready — start in a corner and walk along the walls';
  }

  @override
  Widget build(BuildContext context) {
    final snap = _snap;
    final recording = _phase == _Phase.recording;
    final canStart = _phase == _Phase.preview && _sessionReady && (_last?.isNormal ?? false);
    final canStop = recording && (snap?.canStop ?? false);
    final wantsTape = widget.tapeMeasure && _scale is! DistanceReference;
    return PopScope(
      canPop: _phase == _Phase.preview,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop) _cancel();
      },
      child: Scaffold(
        backgroundColor: Colors.black,
        body: Stack(
          children: [
            const Positioned.fill(child: ArPreview()),
            if (_measuring) const Center(child: _Crosshair()),
            SafeArea(
              child: Column(
                children: [
                  _TopBar(
                    recording: recording,
                    elapsed: snap?.elapsedS ?? 0,
                    frames: _last?.frames ?? 0,
                    depth: _depth && (_last?.depthFrames ?? 0) > 0,
                    onClose: _cancel,
                  ),
                  const SizedBox(height: 8),
                  if (_notice != null)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 6),
                      child: GuidanceBanner(prompts: [GuidancePrompt(PromptKind.tracking, _notice!, PromptLevel.warning)]),
                    ),
                  if (recording && snap != null)
                    GuidanceBanner(prompts: snap.prompts, idleText: 'Good — keep walking slowly')
                  else if (!recording)
                    GuidanceBanner(prompts: const [], idleText: _previewText()),
                  const Spacer(),
                  if (_measuring)
                    _MeasurePanel(
                      firstPointSet: _p1 != null,
                      onMark: _markPoint,
                      onCancel: () async {
                        await _ar.clearMarkers();
                        setState(() {
                          _measuring = false;
                          _p1 = null;
                        });
                      },
                    ),
                  Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 16),
                    child: Row(
                      crossAxisAlignment: CrossAxisAlignment.end,
                      children: [
                        if (widget.tapeMeasure && !_measuring && _phase != _Phase.finishing)
                          _RoundAction(
                            icon: Icons.straighten,
                            label: wantsTape ? 'Measure' : 'Re-measure',
                            highlight: wantsTape && recording && (snap?.elapsedS ?? 0) > 20,
                            onTap: () => setState(() => _measuring = true),
                          ),
                        const Spacer(),
                        if (recording) CoverageMap(engine: _engine, revision: _revision),
                      ],
                    ),
                  ),
                  const SizedBox(height: 12),
                  _RecordButton(
                    recording: recording,
                    enabled: recording ? canStop : canStart,
                    label: recording
                        ? (canStop ? 'Stop' : 'Keep scanning · ${(30 - (snap?.elapsedS ?? 0)).clamp(0, 30).ceil()} s')
                        : (canStart ? 'Record' : 'Waiting for tracking'),
                    onPressed: recording ? () => _stop() : _startRecording,
                  ),
                  const SizedBox(height: 16),
                ],
              ),
            ),
            if (_phase == _Phase.finishing) const _Busy(text: 'Saving the recording…'),
            if (_fatal != null) _FatalOverlay(message: _fatal!, onClose: () => Navigator.of(context).pop()),
          ],
        ),
      ),
    );
  }
}

class _TopBar extends StatelessWidget {
  const _TopBar({
    required this.recording,
    required this.elapsed,
    required this.frames,
    required this.depth,
    required this.onClose,
  });

  final bool recording;
  final double elapsed;
  final int frames;
  final bool depth;
  final VoidCallback onClose;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 8),
      child: Row(
        children: [
          IconButton(
            tooltip: recording ? 'Discard' : 'Close',
            onPressed: onClose,
            icon: const Icon(Icons.close, color: Colors.white),
          ),
          const Spacer(),
          if (recording)
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
              decoration: BoxDecoration(color: Colors.black54, borderRadius: BorderRadius.circular(999)),
              child: Row(
                children: [
                  const Icon(Icons.fiber_manual_record, color: Colors.redAccent, size: 14),
                  const SizedBox(width: 6),
                  Text(formatSeconds(elapsed),
                      style: const TextStyle(color: Colors.white, fontFeatures: [FontFeature.tabularFigures()])),
                  if (depth) ...[
                    const SizedBox(width: 8),
                    const Text('DEPTH', style: TextStyle(color: Colors.lightGreenAccent, fontSize: 11)),
                  ],
                ],
              ),
            ),
          const Spacer(),
          SizedBox(
            width: 48,
            child: recording
                ? Text('$frames', textAlign: TextAlign.center, style: const TextStyle(color: Colors.white70, fontSize: 11))
                : null,
          ),
        ],
      ),
    );
  }
}

class _RecordButton extends StatelessWidget {
  const _RecordButton({required this.recording, required this.enabled, required this.label, required this.onPressed});

  final bool recording;
  final bool enabled;
  final String label;
  final VoidCallback onPressed;

  @override
  Widget build(BuildContext context) {
    return Column(
      children: [
        Semantics(
          button: true,
          enabled: enabled,
          label: label,
          child: GestureDetector(
            onTap: enabled ? onPressed : null,
            child: AnimatedContainer(
              duration: const Duration(milliseconds: 200),
              width: 76,
              height: 76,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                border: Border.all(color: enabled ? Colors.white : Colors.white38, width: 4),
              ),
              child: Center(
                child: AnimatedContainer(
                  duration: const Duration(milliseconds: 200),
                  width: recording ? 30 : 58,
                  height: recording ? 30 : 58,
                  decoration: BoxDecoration(
                    color: enabled ? Colors.red : Colors.red.withValues(alpha: 0.35),
                    borderRadius: BorderRadius.circular(recording ? 6 : 29),
                  ),
                ),
              ),
            ),
          ),
        ),
        const SizedBox(height: 6),
        Text(label, style: const TextStyle(color: Colors.white, fontSize: 13)),
      ],
    );
  }
}

class _RoundAction extends StatelessWidget {
  const _RoundAction({required this.icon, required this.label, required this.onTap, this.highlight = false});

  final IconData icon;
  final String label;
  final VoidCallback onTap;
  final bool highlight;

  @override
  Widget build(BuildContext context) {
    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        Material(
          color: highlight ? Colors.amber : Colors.black54,
          shape: const CircleBorder(),
          child: IconButton(
              onPressed: onTap, icon: Icon(icon, color: highlight ? Colors.black : Colors.white), tooltip: label),
        ),
        const SizedBox(height: 4),
        Text(label, style: const TextStyle(color: Colors.white, fontSize: 12)),
      ],
    );
  }
}

class _MeasurePanel extends StatelessWidget {
  const _MeasurePanel({required this.firstPointSet, required this.onMark, required this.onCancel});

  final bool firstPointSet;
  final VoidCallback onMark;
  final VoidCallback onCancel;

  @override
  Widget build(BuildContext context) {
    return Container(
      margin: const EdgeInsets.all(16),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(color: Colors.black.withValues(alpha: 0.7), borderRadius: BorderRadius.circular(12)),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Text(
            firstPointSet
                ? 'Now aim the cross at the second point.'
                : 'Aim the cross at the first point of something you can tape-measure (≥ 1 m long).',
            textAlign: TextAlign.center,
            style: const TextStyle(color: Colors.white),
          ),
          const SizedBox(height: 8),
          Row(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              TextButton(onPressed: onCancel, child: const Text('Cancel')),
              const SizedBox(width: 8),
              FilledButton.icon(
                onPressed: onMark,
                icon: const Icon(Icons.add_location_alt_outlined),
                label: Text(firstPointSet ? 'Set point 2' : 'Set point 1'),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

class _Crosshair extends StatelessWidget {
  const _Crosshair();

  @override
  Widget build(BuildContext context) {
    return IgnorePointer(
      child: SizedBox(
        width: 44,
        height: 44,
        child: Stack(
          alignment: Alignment.center,
          children: [
            Container(width: 2, height: 44, color: Colors.amberAccent),
            Container(width: 44, height: 2, color: Colors.amberAccent),
            Container(
              width: 10,
              height: 10,
              decoration: BoxDecoration(shape: BoxShape.circle, border: Border.all(color: Colors.amberAccent, width: 2)),
            ),
          ],
        ),
      ),
    );
  }
}

class _Busy extends StatelessWidget {
  const _Busy({required this.text});

  final String text;

  @override
  Widget build(BuildContext context) {
    return Positioned.fill(
      child: ColoredBox(
        color: Colors.black.withValues(alpha: 0.6),
        child: Center(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const CircularProgressIndicator(),
              const SizedBox(height: 12),
              Text(text, style: const TextStyle(color: Colors.white)),
            ],
          ),
        ),
      ),
    );
  }
}

class _FatalOverlay extends StatelessWidget {
  const _FatalOverlay({required this.message, required this.onClose});

  final String message;
  final VoidCallback onClose;

  @override
  Widget build(BuildContext context) {
    return Positioned.fill(
      child: ColoredBox(
        color: Colors.black87,
        child: Center(
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                const Icon(Icons.videocam_off_outlined, color: Colors.white, size: 40),
                const SizedBox(height: 12),
                Text(message, textAlign: TextAlign.center, style: const TextStyle(color: Colors.white)),
                const SizedBox(height: 16),
                FilledButton(onPressed: onClose, child: const Text('Back')),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
