/// Data returned by the Spatial Digital Twin API (`/api/v1`).
library;

const List<String> spaceTypes = ['cafe', 'restaurant', 'retail', 'warehouse', 'event', 'office', 'lobby', 'showroom', 'other'];

/// Roles that may upload scans (backend permission `scan:upload`).
const Set<String> uploadRoles = {'admin', 'manager', 'planner', 'technician'};

/// Roles that may create spaces (`space:create`).
const Set<String> spaceCreateRoles = {'admin', 'manager'};

class User {
  const User({required this.id, required this.email, required this.name, required this.role, required this.orgId});

  factory User.fromJson(Map<String, dynamic> j) => User(
        id: j['id'] as String,
        email: j['email'] as String? ?? '',
        name: j['name'] as String? ?? '',
        role: j['role'] as String? ?? 'viewer',
        orgId: j['org_id'] as String? ?? '',
      );

  final String id;
  final String email;
  final String name;
  final String role;
  final String orgId;

  bool get canUpload => uploadRoles.contains(role);
  bool get canCreateSpaces => spaceCreateRoles.contains(role);

  Map<String, dynamic> toJson() => {'id': id, 'email': email, 'name': name, 'role': role, 'org_id': orgId};
}

class Space {
  const Space({
    required this.id,
    required this.name,
    required this.type,
    this.address,
    this.isPrivateHome = false,
    this.areaM2,
  });

  factory Space.fromJson(Map<String, dynamic> j) => Space(
        id: j['id'] as String,
        name: j['name'] as String? ?? 'Untitled',
        type: j['type'] as String? ?? 'other',
        address: j['address'] as String?,
        isPrivateHome: j['is_private_home'] as bool? ?? false,
        areaM2: (j['area_m2'] as num?)?.toDouble(),
      );

  final String id;
  final String name;
  final String type;
  final String? address;
  final bool isPrivateHome;
  final double? areaM2;
}

class LoginResult {
  const LoginResult({required this.token, required this.expiresAt, required this.user});

  final String token;
  final DateTime expiresAt;
  final User user;
}

class UploadFileState {
  const UploadFileState({required this.name, required this.size, required this.received});

  factory UploadFileState.fromJson(Map<String, dynamic> j) => UploadFileState(
        name: j['name'] as String,
        size: (j['size'] as num).toInt(),
        received: (j['received'] as num?)?.toInt() ?? 0,
      );

  final String name;
  final int size;
  final int received;
}

class UploadSession {
  const UploadSession({required this.chunkSize, required this.files});

  factory UploadSession.fromJson(Map<String, dynamic> j) => UploadSession(
        chunkSize: (j['chunk_size'] as num?)?.toInt() ?? 8 * 1024 * 1024,
        files: [
          for (final f in (j['files'] as List? ?? const [])) UploadFileState.fromJson((f as Map).cast<String, dynamic>())
        ],
      );

  final int chunkSize;
  final List<UploadFileState> files;

  int receivedOf(String name) => files.where((f) => f.name == name).map((f) => f.received).firstOrNull ?? 0;
}

/// Server-side state of a scan (`GET /scans/{id}`).
class ScanInfo {
  const ScanInfo({
    required this.id,
    required this.status,
    this.stage,
    this.progress = 0,
    this.error,
    this.twinId,
  });

  factory ScanInfo.fromJson(Map<String, dynamic> j) => ScanInfo(
        id: j['id'] as String,
        status: j['status'] as String? ?? 'unknown',
        stage: j['stage'] as String?,
        progress: (j['progress'] as num?)?.toDouble() ?? 0,
        error: j['error'] as String?,
        twinId: j['twin_id'] as String?,
      );

  final String id;

  /// uploading | queued | processing | review | failed | cancelled (and later published states).
  final String status;
  final String? stage;
  final double progress;
  final String? error;
  final String? twinId;

  bool get uploadAccepted => status != 'uploading' && status != 'cancelled' && status != 'failed';
  bool get isFinal => status == 'review' || status == 'failed' || status == 'cancelled' || status == 'published';
}

class ChunkResult {
  const ChunkResult({required this.received, required this.complete});

  final int received;
  final bool complete;
}

/// A file declared when creating a scan.
class DeclaredFile {
  const DeclaredFile({required this.name, required this.size, this.sha256});

  final String name;
  final int size;
  final String? sha256;

  Map<String, dynamic> toJson() => {'name': name, 'size': size, if (sha256 != null) 'sha256': sha256};
}
