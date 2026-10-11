import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../api/api_client.dart';
import '../state/auth_session.dart';

class LoginScreen extends StatefulWidget {
  const LoginScreen({super.key});

  @override
  State<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<LoginScreen> {
  final _form = GlobalKey<FormState>();
  late final TextEditingController _server;
  late final TextEditingController _email;
  final _password = TextEditingController();
  bool _busy = false;
  bool _obscure = true;
  String? _error;

  @override
  void initState() {
    super.initState();
    final auth = context.read<AuthSession>();
    _server = TextEditingController(text: auth.serverUrl ?? '');
    _email = TextEditingController(text: auth.lastEmail ?? '');
  }

  @override
  void dispose() {
    _server.dispose();
    _email.dispose();
    _password.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    if (_busy || !(_form.currentState?.validate() ?? false)) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    final auth = context.read<AuthSession>();
    try {
      await auth.signIn(server: _server.text, email: _email.text, password: _password.text);
    } on FormatException catch (e) {
      _error = e.message;
    } on ApiException catch (e) {
      _error = switch (e.status) {
        401 => 'Wrong email or password.',
        404 => 'No Spatial Digital Twin server at this address.',
        _ => e.message,
      };
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  String? _insecureHint() {
    try {
      final origin = normalizeServerUrl(_server.text);
      return isInsecureRemote(origin) ? 'Plain http: your password would travel unencrypted.' : null;
    } on FormatException {
      return null;
    }
  }

  @override
  Widget build(BuildContext context) {
    final auth = context.watch<AuthSession>();
    final scheme = Theme.of(context).colorScheme;
    return Scaffold(
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: AutofillGroup(
                child: Form(
                  key: _form,
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Icon(Icons.view_in_ar_outlined, size: 56, color: scheme.primary),
                      const SizedBox(height: 12),
                      Text('Spatial Digital Twin',
                          textAlign: TextAlign.center, style: Theme.of(context).textTheme.headlineSmall),
                      Text('Walkthrough capture',
                          textAlign: TextAlign.center, style: TextStyle(color: scheme.onSurfaceVariant)),
                      const SizedBox(height: 24),
                      if (auth.sessionExpired)
                        Card(
                          color: scheme.secondaryContainer,
                          child: const Padding(
                            padding: EdgeInsets.all(12),
                            child: Text('Your session expired. Sign in again — queued uploads continue afterwards.'),
                          ),
                        ),
                      TextFormField(
                        controller: _server,
                        keyboardType: TextInputType.url,
                        autocorrect: false,
                        textInputAction: TextInputAction.next,
                        autofillHints: const [AutofillHints.url],
                        decoration: InputDecoration(
                          labelText: 'Server',
                          hintText: 'twin.example.com',
                          prefixIcon: const Icon(Icons.dns_outlined),
                          helperText: _insecureHint(),
                          helperStyle: TextStyle(color: scheme.error),
                        ),
                        onChanged: (_) => setState(() {}),
                        validator: (v) {
                          try {
                            normalizeServerUrl(v ?? '');
                            return null;
                          } on FormatException catch (e) {
                            return e.message;
                          }
                        },
                      ),
                      const SizedBox(height: 12),
                      TextFormField(
                        controller: _email,
                        keyboardType: TextInputType.emailAddress,
                        autocorrect: false,
                        textInputAction: TextInputAction.next,
                        autofillHints: const [AutofillHints.email, AutofillHints.username],
                        decoration: const InputDecoration(labelText: 'Email', prefixIcon: Icon(Icons.alternate_email)),
                        validator: (v) => (v ?? '').contains('@') ? null : 'Enter your email address',
                      ),
                      const SizedBox(height: 12),
                      TextFormField(
                        controller: _password,
                        obscureText: _obscure,
                        textInputAction: TextInputAction.done,
                        autofillHints: const [AutofillHints.password],
                        onFieldSubmitted: (_) => _submit(),
                        decoration: InputDecoration(
                          labelText: 'Password',
                          prefixIcon: const Icon(Icons.lock_outline),
                          suffixIcon: IconButton(
                            tooltip: _obscure ? 'Show password' : 'Hide password',
                            icon: Icon(_obscure ? Icons.visibility_outlined : Icons.visibility_off_outlined),
                            onPressed: () => setState(() => _obscure = !_obscure),
                          ),
                        ),
                        validator: (v) => (v ?? '').isEmpty ? 'Enter your password' : null,
                      ),
                      if (_error != null)
                        Padding(
                          padding: const EdgeInsets.only(top: 12),
                          child: Text(_error!, style: TextStyle(color: scheme.error)),
                        ),
                      const SizedBox(height: 20),
                      FilledButton(
                        onPressed: _busy ? null : _submit,
                        child: _busy
                            ? const SizedBox(width: 20, height: 20, child: CircularProgressIndicator(strokeWidth: 2))
                            : const Text('Sign in'),
                      ),
                      const SizedBox(height: 16),
                      Text(
                        'Scans go to your organisation’s server only. People are masked and faces blurred before '
                        'anything is processed.',
                        textAlign: TextAlign.center,
                        style: Theme.of(context).textTheme.bodySmall?.copyWith(color: scheme.onSurfaceVariant),
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
