import 'dart:async';
import 'dart:io';

import 'package:camera/camera.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';

import '../api/models.dart';
import '../capture/bundle.dart';
import '../capture/capture_store.dart';
import '../capture/scale_reference.dart';
import '../state/auth_session.dart';
import '../util.dart';
import 'review_screen.dart';
import 'widgets/common.dart';

/// Plain video fallback (DT-FR-04) for phones without ARKit/ARCore: no poses, so only duration guidance.
class VideoCaptureScreen extends StatefulWidget {
  const VideoCaptureScreen({super.key, required this.space, this.scaleReference, this.notes = ''});

  final Space space;
  final ScaleReference? scaleReference;
  final String notes;

  @override
  State<VideoCaptureScreen> createState() => _VideoCaptureScreenState();
}

class _VideoCaptureScreenState extends State<VideoCaptureScreen> {
  static const _minSeconds = 30;
  static const _maxSeconds = 19 * 60 + 50;

  CameraController? _cam;
  String? _error;
  bool _recording = false;
  bool _busy = false;
  DateTime? _startedAt;
  Timer? _tick;
  CaptureMeta? _meta;
  late final AppLifecycleListener _lifecycle;

  int get _elapsed => _startedAt == null ? 0 : DateTime.now().difference(_startedAt!).inSeconds;

  @override
  void initState() {
    super.initState();
    SystemChrome.setPreferredOrientations([DeviceOrientation.portraitUp]);
    _lifecycle = AppLifecycleListener(onInactive: _onInactive, onResume: _onResume);
    _init();
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    _tick?.cancel();
    final cam = _cam;
    _cam = null;
    if (_recording && cam != null) {
      cam.stopVideoRecording().then((f) => File(f.path).delete()).ignore();
      if (_meta != null) CaptureStore.discard(_meta!.directory).ignore();
    }
    cam?.dispose();
    SystemChrome.setPreferredOrientations(const []);
    super.dispose();
  }

  Future<void> _init() async {
    try {
      final cameras = await availableCameras();
      if (cameras.isEmpty) throw CameraException('no_camera', 'This phone has no camera.');
      final back = cameras.firstWhere((c) => c.lensDirection == CameraLensDirection.back, orElse: () => cameras.first);
      final cam = CameraController(back, ResolutionPreset.veryHigh, enableAudio: false);
      await cam.initialize();
      await cam.lockCaptureOrientation(DeviceOrientation.portraitUp);
      if (!mounted) {
        await cam.dispose();
        return;
      }
      setState(() {
        _cam = cam;
        _error = null;
      });
    } on CameraException catch (e) {
      if (mounted) setState(() => _error = e.description ?? e.code);
    }
  }

  /// The camera is released when the app is backgrounded; a running recording is kept if it is long enough.
  Future<void> _onInactive() async {
    if (_recording) {
      if (_elapsed >= 10) {
        await _stop(reason: 'Recording stopped because the app went to the background.');
      } else {
        await _discardRecording();
      }
    }
    final cam = _cam;
    if (cam != null && mounted) {
      setState(() => _cam = null);
      await cam.dispose();
    }
  }

  void _onResume() {
    if (_cam == null && mounted && !_busy) _init();
  }

  Future<void> _start() async {
    final cam = _cam;
    final user = context.read<AuthSession>().user;
    final store = context.read<CaptureStore>();
    if (cam == null || user == null || _recording) return;
    final dir = await store.newCaptureDirectory();
    final meta = CaptureMeta(
      directory: dir.path,
      spaceId: widget.space.id,
      spaceName: widget.space.name,
      kind: 'video_upload',
      startedAt: DateTime.now(),
      capturedBy: user.id,
      scaleReference: widget.scaleReference?.toJson(),
      notes: widget.notes,
    );
    try {
      await CaptureStore.writeMeta(meta);
      await cam.startVideoRecording();
      unawaited(HapticFeedback.mediumImpact());
      if (!mounted) return;
      setState(() {
        _meta = meta;
        _recording = true;
        _startedAt = DateTime.now();
      });
      _tick = Timer.periodic(const Duration(seconds: 1), (_) {
        if (!mounted) return;
        if (_elapsed >= _maxSeconds) {
          _stop(reason: 'Stopped at the 20-minute limit.');
        } else {
          setState(() {});
        }
      });
    } on CameraException catch (e) {
      await CaptureStore.discard(dir.path);
      if (mounted) await showMessage(context, title: 'Could not record', message: e.description ?? e.code);
    }
  }

  Future<void> _discardRecording() async {
    final cam = _cam;
    _tick?.cancel();
    _recording = false;
    try {
      if (cam != null) await File((await cam.stopVideoRecording()).path).delete();
    } on Object {
      // nothing recorded
    }
    if (_meta != null) await CaptureStore.discard(_meta!.directory);
    _meta = null;
    if (mounted) setState(() {});
  }

  Future<void> _stop({String? reason}) async {
    final cam = _cam;
    final meta = _meta;
    if (!_recording || cam == null || meta == null || _busy) return;
    _tick?.cancel();
    setState(() => _busy = true);
    try {
      final file = await cam.stopVideoRecording();
      _recording = false;
      // Move the file out of the camera cache straight away so a crash cannot lose it.
      final ext = file.path.toLowerCase().endsWith('.mov') ? 'mov' : 'mp4';
      final target = joinPath(meta.directory, 'video.$ext');
      try {
        await File(file.path).rename(target);
      } on FileSystemException {
        await File(file.path).copy(target);
        await File(file.path).delete();
      }
      meta
        ..videoPath = target
        ..warnings = [
          ?reason,
          'Plain video: no device poses, so dimensions are less accurate than an AR walkthrough.',
          if (widget.scaleReference == null) 'No scale reference — set one in the review step on the web app.',
          if (_elapsed < 60) 'Short video — small rooms only.',
        ];
      await CaptureStore.writeMeta(meta);
      if (!mounted) return;
      await Navigator.of(context)
          .pushReplacement(MaterialPageRoute<void>(builder: (_) => ReviewScreen(meta: meta)));
    } on Object catch (e) {
      await CaptureStore.discard(meta.directory);
      if (!mounted) return;
      setState(() {
        _recording = false;
        _meta = null;
      });
      await showMessage(context, title: 'Recording not saved', message: e is CameraException ? (e.description ?? e.code) : '$e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _close() async {
    if (_recording) {
      final ok = await confirm(context,
          title: 'Discard this recording?', message: 'The video will be deleted.', confirmLabel: 'Discard', destructive: true);
      if (!ok) return;
      await _discardRecording();
    }
    if (mounted) Navigator.of(context).pop();
  }

  @override
  Widget build(BuildContext context) {
    final cam = _cam;
    final canStop = _recording && _elapsed >= _minSeconds && !_busy;
    return PopScope(
      canPop: !_recording && !_busy,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop) _close();
      },
      child: Scaffold(
        backgroundColor: Colors.black,
        body: Stack(
          children: [
            if (cam != null && cam.value.isInitialized) Center(child: CameraPreview(cam)),
            if (_error != null)
              Center(
                child: Padding(
                  padding: const EdgeInsets.all(24),
                  child: Text(_error!, textAlign: TextAlign.center, style: const TextStyle(color: Colors.white)),
                ),
              ),
            SafeArea(
              child: Column(
                children: [
                  Row(
                    children: [
                      IconButton(onPressed: _close, icon: const Icon(Icons.close, color: Colors.white)),
                      const Spacer(),
                      if (_recording)
                        Text(formatDuration(Duration(seconds: _elapsed)),
                            style: const TextStyle(color: Colors.white, fontSize: 16)),
                      const Spacer(),
                      const SizedBox(width: 48),
                    ],
                  ),
                  GuidanceBanner(
                    prompts: const [],
                    idleText: !_recording
                        ? 'Start in a corner; walk slowly along the walls'
                        : _elapsed < _minSeconds
                            ? 'Keep scanning'
                            : 'Point at every corner, then loop back to the start',
                  ),
                  const Spacer(),
                  Padding(
                    padding: const EdgeInsets.only(bottom: 24),
                    child: FilledButton.icon(
                      style: FilledButton.styleFrom(
                          backgroundColor: Colors.red, padding: const EdgeInsets.symmetric(horizontal: 28, vertical: 16)),
                      onPressed: _busy || cam == null
                          ? null
                          : _recording
                              ? (canStop ? () => _stop() : null)
                              : _start,
                      icon: Icon(_recording ? Icons.stop : Icons.fiber_manual_record),
                      label: Text(_recording
                          ? (canStop ? 'Stop' : 'Keep scanning · ${_minSeconds - _elapsed} s')
                          : 'Record'),
                    ),
                  ),
                ],
              ),
            ),
            if (_busy) const Center(child: CircularProgressIndicator()),
          ],
        ),
      ),
    );
  }
}
