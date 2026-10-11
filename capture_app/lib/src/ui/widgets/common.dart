import 'package:flutter/material.dart';

import '../../capture/guidance.dart';

/// Primary capture prompt (large) plus the other active prompts as chips.
class GuidanceBanner extends StatelessWidget {
  const GuidanceBanner({super.key, required this.prompts, this.idleText});

  final List<GuidancePrompt> prompts;

  /// Shown when there is nothing to fix.
  final String? idleText;

  @override
  Widget build(BuildContext context) {
    final primary = prompts.isEmpty ? null : prompts.first;
    final warning = primary?.level == PromptLevel.warning;
    final text = primary?.text ?? idleText;
    if (text == null) return const SizedBox.shrink();
    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        Semantics(
          liveRegion: true,
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 200),
            margin: const EdgeInsets.symmetric(horizontal: 16),
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
            decoration: BoxDecoration(
              color: (warning ? const Color(0xFFB45309) : Colors.black).withValues(alpha: 0.72),
              borderRadius: BorderRadius.circular(12),
            ),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(warning ? Icons.warning_amber_rounded : Icons.info_outline, color: Colors.white, size: 22),
                const SizedBox(width: 8),
                Flexible(
                  child: Text(text,
                      style: const TextStyle(color: Colors.white, fontSize: 17, fontWeight: FontWeight.w600)),
                ),
              ],
            ),
          ),
        ),
        if (prompts.length > 1)
          Padding(
            padding: const EdgeInsets.only(top: 6),
            child: Wrap(
              spacing: 6,
              runSpacing: 6,
              alignment: WrapAlignment.center,
              children: [
                for (final p in prompts.skip(1))
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                    decoration: BoxDecoration(
                      color: Colors.black.withValues(alpha: 0.55),
                      borderRadius: BorderRadius.circular(999),
                    ),
                    child: Text(p.text, style: const TextStyle(color: Colors.white, fontSize: 12)),
                  ),
              ],
            ),
          ),
      ],
    );
  }
}

/// Yes/no dialog; returns true when confirmed.
Future<bool> confirm(
  BuildContext context, {
  required String title,
  required String message,
  String confirmLabel = 'OK',
  String cancelLabel = 'Cancel',
  bool destructive = false,
}) async {
  final result = await showDialog<bool>(
    context: context,
    builder: (context) => AlertDialog(
      title: Text(title),
      content: Text(message),
      actions: [
        TextButton(onPressed: () => Navigator.pop(context, false), child: Text(cancelLabel)),
        FilledButton(
          style: destructive ? FilledButton.styleFrom(backgroundColor: Theme.of(context).colorScheme.error) : null,
          onPressed: () => Navigator.pop(context, true),
          child: Text(confirmLabel),
        ),
      ],
    ),
  );
  return result ?? false;
}

Future<void> showMessage(BuildContext context, {required String title, required String message}) => showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(title),
        content: Text(message),
        actions: [TextButton(onPressed: () => Navigator.pop(context), child: const Text('OK'))],
      ),
    );

void snack(BuildContext context, String text) {
  ScaffoldMessenger.of(context)
    ..hideCurrentSnackBar()
    ..showSnackBar(SnackBar(content: Text(text)));
}

/// Label/value row for summaries.
class InfoRow extends StatelessWidget {
  const InfoRow(this.label, this.value, {super.key});

  final String label;
  final String value;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 3),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            width: 140,
            child: Text(label, style: TextStyle(color: Theme.of(context).colorScheme.onSurfaceVariant)),
          ),
          Expanded(child: Text(value)),
        ],
      ),
    );
  }
}

IconData spaceTypeIcon(String type) => switch (type) {
      'cafe' => Icons.local_cafe_outlined,
      'restaurant' => Icons.restaurant_outlined,
      'retail' => Icons.storefront_outlined,
      'warehouse' => Icons.warehouse_outlined,
      'event' => Icons.celebration_outlined,
      'office' => Icons.business_outlined,
      'lobby' => Icons.meeting_room_outlined,
      'showroom' => Icons.weekend_outlined,
      _ => Icons.place_outlined,
    };
