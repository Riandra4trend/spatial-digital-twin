import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../api/api_client.dart';
import '../api/models.dart';
import '../state/auth_session.dart';
import '../upload/upload_queue.dart';
import 'capture_setup_screen.dart';
import 'settings_screen.dart';
import 'uploads_screen.dart';
import 'widgets/common.dart';

const _kSpacesCache = 'spaces.cache';

/// Pick the space to scan. Works offline from the last list so a site can be captured without signal and uploaded
/// later.
class SpacesScreen extends StatefulWidget {
  const SpacesScreen({super.key});

  @override
  State<SpacesScreen> createState() => _SpacesScreenState();
}

class _SpacesScreenState extends State<SpacesScreen> {
  List<Space>? _spaces;
  String? _error;
  bool _loading = false;
  bool _offline = false;
  String _query = '';

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    final api = context.read<ApiClient>();
    final prefs = await SharedPreferences.getInstance();
    try {
      final list = await api.spaces();
      await prefs.setString(
          _kSpacesCache,
          jsonEncode([
            for (final s in list)
              {'id': s.id, 'name': s.name, 'type': s.type, 'address': s.address, 'is_private_home': s.isPrivateHome}
          ]));
      if (!mounted) return;
      setState(() {
        _spaces = list;
        _offline = false;
      });
    } on ApiException catch (e) {
      if (!mounted) return;
      final cached = prefs.getString(_kSpacesCache);
      setState(() {
        if (e.isNetwork && cached != null) {
          _spaces = [for (final j in jsonDecode(cached) as List) Space.fromJson((j as Map).cast<String, dynamic>())];
          _offline = true;
        } else {
          _error = e.message;
        }
      });
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  void _open(Space space) {
    final user = context.read<AuthSession>().user;
    if (user == null) return;
    if (!user.canUpload) {
      snack(context, 'Your role (${user.role}) cannot upload scans. Ask an admin or manager.');
      return;
    }
    Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => CaptureSetupScreen(space: space)));
  }

  Future<void> _newSpace() async {
    final created = await showDialog<Space>(context: context, builder: (_) => const _NewSpaceDialog());
    if (created == null || !mounted) return;
    await _load();
    if (mounted) _open(created);
  }

  @override
  Widget build(BuildContext context) {
    final user = context.watch<AuthSession>().user;
    final spaces = (_spaces ?? const <Space>[])
        .where((s) =>
            _query.isEmpty ||
            s.name.toLowerCase().contains(_query) ||
            (s.address ?? '').toLowerCase().contains(_query))
        .toList();
    return Scaffold(
      appBar: AppBar(
        title: const Text('Choose a space'),
        actions: [
          Consumer<UploadQueue>(
            builder: (context, queue, _) => IconButton(
              tooltip: 'Uploads',
              icon: Badge(
                isLabelVisible: queue.activeCount > 0,
                label: Text('${queue.activeCount}'),
                child: const Icon(Icons.cloud_upload_outlined),
              ),
              onPressed: () => Navigator.of(context)
                  .push(MaterialPageRoute<void>(builder: (_) => const UploadsScreen())),
            ),
          ),
          IconButton(
            tooltip: 'Settings',
            icon: const Icon(Icons.settings_outlined),
            onPressed: () =>
                Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => const SettingsScreen())),
          ),
        ],
      ),
      floatingActionButton: (user?.canCreateSpaces ?? false) && !_offline
          ? FloatingActionButton.extended(
              onPressed: _newSpace, icon: const Icon(Icons.add), label: const Text('New space'))
          : null,
      body: Column(
        children: [
          if (_offline)
            MaterialBanner(
              content: const Text('Offline — showing the last known spaces. Recordings upload when you are back online.'),
              leading: const Icon(Icons.cloud_off_outlined),
              actions: [TextButton(onPressed: _load, child: const Text('Retry'))],
            ),
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 12, 16, 4),
            child: TextField(
              decoration: const InputDecoration(
                prefixIcon: Icon(Icons.search),
                hintText: 'Search spaces',
                border: OutlineInputBorder(),
                isDense: true,
              ),
              onChanged: (v) => setState(() => _query = v.trim().toLowerCase()),
            ),
          ),
          Expanded(
            child: RefreshIndicator(
              onRefresh: _load,
              child: _body(spaces),
            ),
          ),
        ],
      ),
    );
  }

  Widget _body(List<Space> spaces) {
    if (_spaces == null && _loading) return const Center(child: CircularProgressIndicator());
    if (_spaces == null && _error != null) {
      return ListView(
        children: [
          const SizedBox(height: 80),
          Icon(Icons.error_outline, size: 40, color: Theme.of(context).colorScheme.error),
          Padding(
            padding: const EdgeInsets.all(16),
            child: Text(_error!, textAlign: TextAlign.center),
          ),
          Center(child: FilledButton.tonal(onPressed: _load, child: const Text('Try again'))),
        ],
      );
    }
    if (spaces.isEmpty) {
      return ListView(
        children: [
          const SizedBox(height: 80),
          Center(child: Text(_query.isEmpty ? 'No spaces yet.' : 'No space matches “$_query”.')),
        ],
      );
    }
    return ListView.separated(
      itemCount: spaces.length,
      separatorBuilder: (_, _) => const Divider(height: 1),
      itemBuilder: (context, i) {
        final s = spaces[i];
        return ListTile(
          leading: CircleAvatar(child: Icon(spaceTypeIcon(s.type))),
          title: Text(s.name),
          subtitle: Text([s.type, if (s.address != null && s.address!.isNotEmpty) s.address!].join(' · ')),
          trailing: s.isPrivateHome
              ? const Tooltip(message: 'Private home', child: Icon(Icons.home_outlined))
              : const Icon(Icons.chevron_right),
          onTap: () => _open(s),
        );
      },
    );
  }
}

class _NewSpaceDialog extends StatefulWidget {
  const _NewSpaceDialog();

  @override
  State<_NewSpaceDialog> createState() => _NewSpaceDialogState();
}

class _NewSpaceDialogState extends State<_NewSpaceDialog> {
  final _form = GlobalKey<FormState>();
  final _name = TextEditingController();
  final _address = TextEditingController();
  String _type = 'cafe';
  bool _privateHome = false;
  bool _busy = false;
  String? _error;

  @override
  void dispose() {
    _name.dispose();
    _address.dispose();
    super.dispose();
  }

  Future<void> _create() async {
    if (!(_form.currentState?.validate() ?? false)) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    final api = context.read<ApiClient>();
    try {
      final s = await api.createSpace(
          name: _name.text, type: _type, address: _address.text, isPrivateHome: _privateHome);
      if (mounted) Navigator.pop(context, s);
    } on ApiException catch (e) {
      if (mounted) setState(() => _error = e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: const Text('New space'),
      content: Form(
        key: _form,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              TextFormField(
                controller: _name,
                autofocus: true,
                decoration: const InputDecoration(labelText: 'Name'),
                validator: (v) => (v ?? '').trim().isEmpty ? 'Enter a name' : null,
              ),
              DropdownButtonFormField<String>(
                initialValue: _type,
                decoration: const InputDecoration(labelText: 'Type'),
                items: [for (final t in spaceTypes) DropdownMenuItem(value: t, child: Text(t))],
                onChanged: (v) => setState(() => _type = v ?? 'other'),
              ),
              TextFormField(controller: _address, decoration: const InputDecoration(labelText: 'Address (optional)')),
              CheckboxListTile(
                contentPadding: EdgeInsets.zero,
                value: _privateHome,
                onChanged: (v) => setState(() => _privateHome = v ?? false),
                title: const Text('Private home'),
                subtitle: const Text('Extra privacy safeguards apply'),
              ),
              if (_error != null) Text(_error!, style: TextStyle(color: Theme.of(context).colorScheme.error)),
            ],
          ),
        ),
      ),
      actions: [
        TextButton(onPressed: _busy ? null : () => Navigator.pop(context), child: const Text('Cancel')),
        FilledButton(onPressed: _busy ? null : _create, child: const Text('Create')),
      ],
    );
  }
}
