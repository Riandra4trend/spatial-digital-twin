import 'dart:io';

import 'package:flutter/material.dart';
import 'package:permission_handler/permission_handler.dart';
import 'package:provider/provider.dart';
import 'package:sdt_ar_capture/sdt_ar_capture.dart';

import '../api/models.dart';
import '../capture/capture_store.dart';
import '../capture/scale_reference.dart';
import '../util.dart';
import 'ar_capture_screen.dart';
import 'video_capture_screen.dart';
import 'widgets/common.dart';

enum CaptureMode { ar, video }

enum ScaleMode { automatic, tape, aruco }

/// Consent checklist, capture mode and scale reference (DT-FR-01/03) before recording.
class CaptureSetupScreen extends StatefulWidget {
  const CaptureSetupScreen({super.key, required this.space});

  final Space space;

  @override
  State<CaptureSetupScreen> createState() => _CaptureSetupScreenState();
}

class _CaptureSetupScreenState extends State<CaptureSetupScreen> {
  ArCapabilities? _caps;
  bool _checking = true;
  bool _ownerConsent = false;
  bool _peopleInformed = false;
  bool _privateAck = false;
  CaptureMode _mode = CaptureMode.ar;
  ScaleMode _scale = ScaleMode.automatic;
  String _dictionary = arucoDictionaries.first;
  final _markerId = TextEditingController(text: '0');
  final _markerCm = TextEditingController(text: '20');
  final _notes = TextEditingController();
  bool _starting = false;

  @override
  void initState() {
    super.initState();
    _checkDevice();
  }

  @override
  void dispose() {
    _markerId.dispose();
    _markerCm.dispose();
    _notes.dispose();
    super.dispose();
  }

  Future<void> _checkDevice() async {
    ArCapabilities caps;
    try {
      caps = await ArCapture.instance.capabilities().timeout(const Duration(seconds: 15));
    } on Object {
      caps = ArCapabilities.unsupported; // no plugin / platform error / ARCore check stuck
    }
    if (!mounted) return;
    setState(() {
      _caps = caps;
      _checking = false;
      _mode = caps.arSupported ? CaptureMode.ar : CaptureMode.video;
      if (_mode == CaptureMode.video && _scale == ScaleMode.tape) _scale = ScaleMode.automatic;
    });
  }

  bool get _consentComplete => _ownerConsent && _peopleInformed && (!widget.space.isPrivateHome || _privateAck);

  ScaleReference? _scaleReference() {
    if (_scale != ScaleMode.aruco) return null;
    return ArucoReference(
      sizeM: (double.tryParse(_markerCm.text.replaceAll(',', '.')) ?? 0) / 100,
      markerId: int.tryParse(_markerId.text) ?? -1,
      dictionary: _dictionary,
    );
  }

  Future<void> _start() async {
    if (!_consentComplete || _starting) return;
    final scale = _scaleReference();
    final problems = scale?.validate() ?? const <String>[];
    if (problems.isNotEmpty) {
      snack(context, problems.first);
      return;
    }
    setState(() => _starting = true);
    try {
      final status = await Permission.camera.request();
      if (!mounted) return;
      if (!status.isGranted) {
        if (status.isPermanentlyDenied || status.isRestricted) {
          final open = await confirm(context,
              title: 'Camera access needed',
              message: 'Allow camera access in the system settings to record a walkthrough.',
              confirmLabel: 'Open settings');
          if (open) await openAppSettings();
        } else {
          snack(context, 'The camera permission is required to record.');
        }
        return;
      }

      var mode = _mode;
      if (mode == CaptureMode.ar && Platform.isAndroid) {
        final r = await ArCapture.instance.ensureInstalled();
        if (!mounted) return;
        if (r == 'install_requested') {
          snack(context, 'Install “Google Play Services for AR”, then tap Start again.');
          return;
        }
        if (r != 'ready') {
          final useVideo = await confirm(context,
              title: 'AR is not available',
              message: 'This phone cannot record an AR walkthrough ($r). Record a plain video instead? '
                  'It is less accurate; add an ArUco marker for scale.',
              confirmLabel: 'Record video');
          if (!useVideo || !mounted) return;
          mode = CaptureMode.video;
          setState(() => _mode = CaptureMode.video);
        }
      }

      final store = context.read<CaptureStore>();
      int? free;
      try {
        free = await ArCapture.instance.freeDiskBytes(store.root.path);
      } on Object {
        free = null;
      }
      if (!mounted) return;
      if (free != null && free < 600 * 1024 * 1024) {
        await showMessage(context,
            title: 'Not enough storage',
            message: 'Only ${formatBytes(free)} free. Free at least 2 GB before recording a walkthrough.');
        return;
      }
      if (free != null && free < 2 * 1024 * 1024 * 1024) {
        final go = await confirm(context,
            title: 'Low storage',
            message: 'Only ${formatBytes(free)} free; a long walkthrough can need up to 2 GB. Recording stops '
                'automatically if storage runs out.',
            confirmLabel: 'Record anyway');
        if (!go || !mounted) return;
      }

      final route = mode == CaptureMode.ar
          ? MaterialPageRoute<void>(
              builder: (_) => ArCaptureScreen(
                space: widget.space,
                capabilities: _caps ?? ArCapabilities.unsupported,
                tapeMeasure: _scale == ScaleMode.tape,
                scaleReference: scale,
                notes: _notes.text.trim(),
              ),
            )
          : MaterialPageRoute<void>(
              builder: (_) => VideoCaptureScreen(space: widget.space, scaleReference: scale, notes: _notes.text.trim()),
            );
      await Navigator.of(context).push(route);
    } finally {
      if (mounted) setState(() => _starting = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final caps = _caps;
    final scheme = Theme.of(context).colorScheme;
    return Scaffold(
      appBar: AppBar(title: Text(widget.space.name)),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          Card(
            child: Padding(
              padding: const EdgeInsets.all(16),
              child: _checking
                  ? const Row(children: [
                      SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2)),
                      SizedBox(width: 12),
                      Text('Checking this phone…'),
                    ])
                  : Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text('This phone', style: Theme.of(context).textTheme.titleMedium),
                        const SizedBox(height: 8),
                        InfoRow('Device', '${caps!.model} · ${caps.os}'),
                        InfoRow('AR tracking', caps.arSupported ? 'Available' : (caps.unsupportedReason ?? 'Not available')),
                        InfoRow(
                            'Depth',
                            caps.hasLidar
                                ? 'LiDAR — best accuracy'
                                : caps.hasDepthApi
                                    ? 'ARCore depth'
                                    : 'None — scale from motion tracking'),
                      ],
                    ),
            ),
          ),
          const SizedBox(height: 8),
          Card(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 16, 16, 0),
                  child: Text('Privacy & consent', style: Theme.of(context).textTheme.titleMedium),
                ),
                CheckboxListTile(
                  value: _ownerConsent,
                  onChanged: (v) => setState(() => _ownerConsent = v ?? false),
                  title: const Text('The owner of this space agreed to this scan'),
                ),
                CheckboxListTile(
                  value: _peopleInformed,
                  onChanged: (v) => setState(() => _peopleInformed = v ?? false),
                  title: const Text('People present were told; I avoid filming them'),
                  subtitle: const Text('People are masked and faces blurred automatically before processing.'),
                ),
                if (widget.space.isPrivateHome)
                  CheckboxListTile(
                    value: _privateAck,
                    onChanged: (v) => setState(() => _privateAck = v ?? false),
                    title: const Text('Private home: I will not film documents, screens or photos'),
                  ),
              ],
            ),
          ),
          const SizedBox(height: 8),
          Card(
            child: Padding(
              padding: const EdgeInsets.all(16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text('Capture', style: Theme.of(context).textTheme.titleMedium),
                  const SizedBox(height: 8),
                  SegmentedButton<CaptureMode>(
                    segments: [
                      ButtonSegment(
                        value: CaptureMode.ar,
                        label: const Text('AR walkthrough'),
                        icon: const Icon(Icons.view_in_ar),
                        enabled: caps?.arSupported ?? false,
                      ),
                      const ButtonSegment(
                          value: CaptureMode.video, label: Text('Plain video'), icon: Icon(Icons.videocam_outlined)),
                    ],
                    selected: {_mode},
                    onSelectionChanged: (s) => setState(() {
                      _mode = s.first;
                      if (_mode == CaptureMode.video && _scale == ScaleMode.tape) _scale = ScaleMode.automatic;
                    }),
                  ),
                  const SizedBox(height: 6),
                  Text(
                    _mode == CaptureMode.ar
                        ? 'Records video with device poses and live coverage guidance (recommended).'
                        : 'Video only: less accurate. Use an ArUco marker or set the scale in the review step.',
                    style: TextStyle(color: scheme.onSurfaceVariant),
                  ),
                  const SizedBox(height: 16),
                  Text('Scale reference', style: Theme.of(context).textTheme.titleSmall),
                  const SizedBox(height: 8),
                  SegmentedButton<ScaleMode>(
                    segments: [
                      const ButtonSegment(value: ScaleMode.automatic, label: Text('Automatic')),
                      ButtonSegment(
                          value: ScaleMode.tape, label: const Text('Tape'), enabled: _mode == CaptureMode.ar),
                      const ButtonSegment(value: ScaleMode.aruco, label: Text('Marker')),
                    ],
                    selected: {_scale},
                    onSelectionChanged: (s) => setState(() => _scale = s.first),
                  ),
                  const SizedBox(height: 6),
                  Text(
                    switch (_scale) {
                      ScaleMode.automatic => caps?.hasLidar ?? false
                          ? 'LiDAR gives metric scale; nothing else needed.'
                          : 'Scale from motion tracking (about ±2 %). Add a reference for tighter dimensions.',
                      ScaleMode.tape => 'During the walkthrough, mark two points (e.g. counter ends) and type the '
                          'tape-measured distance.',
                      ScaleMode.aruco => 'Place a printed ArUco marker flat and in view for a few seconds.',
                    },
                    style: TextStyle(color: scheme.onSurfaceVariant),
                  ),
                  if (_scale == ScaleMode.aruco) ...[
                    const SizedBox(height: 8),
                    Row(
                      children: [
                        Expanded(
                          child: TextField(
                            controller: _markerCm,
                            keyboardType: const TextInputType.numberWithOptions(decimal: true),
                            decoration: const InputDecoration(labelText: 'Marker size (cm)', helperText: 'black square edge'),
                          ),
                        ),
                        const SizedBox(width: 12),
                        SizedBox(
                          width: 90,
                          child: TextField(
                            controller: _markerId,
                            keyboardType: TextInputType.number,
                            decoration: const InputDecoration(labelText: 'Marker id'),
                          ),
                        ),
                      ],
                    ),
                    DropdownButtonFormField<String>(
                      initialValue: _dictionary,
                      decoration: const InputDecoration(labelText: 'Dictionary'),
                      items: [for (final d in arucoDictionaries) DropdownMenuItem(value: d, child: Text(d))],
                      onChanged: (v) => setState(() => _dictionary = v ?? arucoDictionaries.first),
                    ),
                  ],
                  const SizedBox(height: 12),
                  TextField(
                    controller: _notes,
                    maxLines: 2,
                    decoration: const InputDecoration(labelText: 'Notes for the reviewer (optional)'),
                  ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 8),
          const Card(
            child: ExpansionTile(
              leading: Icon(Icons.tips_and_updates_outlined),
              title: Text('How to scan well'),
              childrenPadding: EdgeInsets.fromLTRB(16, 0, 16, 16),
              expandedCrossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text('• Turn on all lights and open the doors you want captured.\n'
                    '• Start in a corner. Walk slowly along the walls with the phone at chest height, tilted slightly '
                    'down.\n'
                    '• Point at every corner from within 3 m.\n'
                    '• Finish with a second loop through the middle and end where you started.\n'
                    '• Avoid pointing at people; never film screens or documents.'),
              ],
            ),
          ),
          const SizedBox(height: 16),
          FilledButton.icon(
            onPressed: !_checking && _consentComplete && !_starting ? _start : null,
            icon: const Icon(Icons.fiber_manual_record),
            label: Text(_consentComplete ? 'Start' : 'Confirm consent to start'),
          ),
        ],
      ),
    );
  }
}
