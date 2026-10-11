# SDT Capture — walkthrough capture app

Flutter app for iOS and Android that records a guided walkthrough of a space and uploads it to the Spatial
Digital Twin backend (PRD 2: DT-FR-01 … DT-FR-05).

* **AR walkthrough** (ARKit / ARCore). Records H.264 video, a camera-to-world pose and intrinsics for every encoded
  frame, and LiDAR or ARCore depth when the phone has it. The output follows [docs/CAPTURE_BUNDLE.md](../docs/CAPTURE_BUNDLE.md).
* **Live guidance** (DT-FR-02). Prompts for *Slow down*, *Move slower and point at textured areas*, *Turn on more
  lights*, *Keep scanning* (stop is disabled for the first 30 s), *Cover the corners* and *Do a second loop*. A
  coverage mini-map shows floor cells seen from at least two viewpoints (green) or only once (red), the walked path,
  the loop-closure ring and the corners still to cover. The thresholds match §5 of the bundle contract, and the
  server re-checks them.
* **Scale reference** (DT-FR-03). Either automatic (device tracking or LiDAR), a tape measure (two points marked
  in AR plus the measured distance, with a sanity check against the AR distance), or a printed ArUco marker.
* **Plain-video fallback** (DT-FR-04). Phones without ARCore or ARKit record an ordinary video, uploaded as `video_upload`.
* **Resumable, offline-tolerant uploads** (DT-FR-05). Uploads go through a persistent queue: chunked PUTs,
  reconciliation of server offsets, SHA-256 verification, exponential back-off, Wi-Fi-only mode with a
  per-upload "use mobile data" override, and pause/resume after a token expires. The queue survives app restarts,
  and recordings that never reached the queue (for example after a crash) can be recovered from the Uploads screen.
* **Privacy**: an owner-consent checklist (with an extra step for private homes), local copies deleted after
  upload by default, capture files kept out of device backups, the token kept in the Keychain or Keystore, and
  people masked and faces blurred server-side before processing.

## Layout

```
lib/
  main.dart                     wiring: API client, auth, settings, capture store, upload queue
  src/api/                      REST client (/api/v1), models, FastAPI error parsing
  src/capture/
    geometry.dart               column-major poses, pixel rays
    coverage.dart               0.5 m floor grid, viewpoints, obstacle-aware ray casting, extent corners
    guidance.dart               DT-FR-02 rules → prompts, forced stops, manifest coverage/quality
    scale_reference.dart        distance / ArUco references (+ validation mirrored from the backend)
    stored_zip.dart             streaming "stored" ZIP writer + CRC-32 for depth.zip
    bundle.dart                 manifest.json builder, packaging (depth.zip on an isolate)
    capture_store.dart          capture directories, capture.json sidecar, crash recovery
  src/upload/                   UploadTask + UploadQueue (persistent, resumable)
  src/state/                    AuthSession (secure token), AppSettings
  src/ui/                       login, spaces, consent/setup, AR capture, plain video, review, uploads, settings
packages/sdt_ar_capture/        local Flutter plugin: native recorders
  ios/Classes/                  ARKit session, AVAssetWriter H.264, LiDAR depth → 16-bit PNG, ARSCNView preview
  android/src/main/kotlin/      ARCore session, GL camera preview, MediaCodec/MediaMuxer H.264, depth → PNG
tool/configure_native.dart      patches the generated Android/iOS projects (see below)
test/                           unit + widget tests, optional live-server integration test
```

The native code lives in a plugin, so Flutter registers it automatically and the generated `AppDelegate` or
`MainActivity` never needs editing.

## Build

Requirements: Flutter ≥ 3.44 (Dart ≥ 3.12). For iOS: Xcode 16+ and an iPhone or iPad with ARKit (A12 or newer
recommended; LiDAR models give the best accuracy). For Android: Android Studio or the SDK with API 35, and a
phone [supported by ARCore](https://developers.google.com/ar/devices). AR does not work in simulators or emulators.

```bash
cd capture_app
flutter create --platforms=android,ios --org com.spatialtwin .   # generates android/ and ios/ shells only
dart tool/configure_native.dart                                   # minSdk 24, permissions, ATS, display name
flutter pub get
flutter run                                                       # on a physical device
```

`configure_native.dart` is idempotent. It makes these changes:

| Platform | Change |
| --- | --- |
| Android | `minSdk = max(24, flutter.minSdkVersion)` (ARCore and camera), `INTERNET` permission for release builds, cleartext HTTP in **debug builds only** (for LAN dev servers), app label |
| iOS | `NSCameraUsageDescription`, `NSLocalNetworkUsageDescription`, ATS `NSAllowsLocalNetworking`, display name, deployment target ≥ 13, `PERMISSION_CAMERA=1` for `permission_handler` when CocoaPods is used |

If the iOS project uses CocoaPods, the Podfile only appears after the first iOS build, so run the script once more after that build.

The plugin's own manifest declares ARCore as **optional**, so the app installs on any phone. When ARCore is missing,
the app offers to install *Google Play Services for AR* and otherwise falls back to plain video.

### Release checklist

* Point users at an **https** server. Plain http is accepted only for LAN development, and the login screen warns about it.
* Android: configure signing in `android/app/build.gradle.kts`. iOS: set the team and bundle id in Xcode.
* App Store / Play privacy forms: the app collects camera video of spaces (not of users) and uploads it to the
  customer's own server; there is no analytics or third-party SDK, and ARCore is Google's on-device SDK.

## Using the app

1. Sign in with the server address (`twin.example.com`; `/api/v1` is optional) and your account. Technicians,
   planners, managers and admins can upload; viewers cannot.
2. Pick a space (the list is cached, so you can record offline). Managers can create spaces.
3. Confirm consent, choose the AR walkthrough or plain video, and pick a scale reference.
4. Record: start in a corner, walk along the walls at chest height, point at every corner from within 3 m, then make
   a second loop and finish where you started. Follow the prompts; the mini-map turns green as the floor is covered.
5. Review the summary and warnings, then **Upload** or **Discard**. Uploads continue in the background while the app
   is open, resume after restarts, and wait for Wi-Fi unless you allow mobile data.

Automatic safeguards:

| Situation | Behaviour |
| --- | --- |
| App backgrounded / phone call during AR recording | The native recorder finalises the file and the app opens the review screen |
| Phone overheating (`critical`), storage < 300 MB, 19 m 50 s reached | Recording stops and is saved |
| Encoder or AR session failure | Partial files are deleted and the error is shown |
| Camera interrupted, then resumed | ARKit/ARCore relocalises; frames with limited tracking are marked and ignored by the server |
| Token expired during upload | The upload pauses; after signing in again it resumes from the server's offset |
| Server says the chunk offset is wrong / chunk too large / checksum mismatch | The app resyncs, halves the chunk size, or re-sends the dropped file |
| `/complete` response lost | Recognised as done via the scan status (no duplicate scan) |
| Scan deleted on the server | The upload fails with an explanation; **Retry** uploads it as a new scan |

## Tests

```bash
flutter test                                    # unit + widget tests
# Optional: full round trip against a running backend (see backend/README.md for the demo server)
SDT_IT_SERVER=http://127.0.0.1:8000 SDT_IT_CAPTURE=/path/to/raw/capture flutter test test/server_integration_test.dart
```

`SDT_IT_CAPTURE` is a directory laid out the way the native recorder leaves it (`video.mp4`, `frames.jsonl`,
`depth/*.png`, plus a `manifest_input.json`). You can generate one with `backend/app/pipeline/synthetic.py`
(`write_bundle`), then unzip its `depth.zip` into `depth/` and rename `manifest.json` to `manifest_input.json`.

The tests cover the guidance thresholds, coverage and corner detection, the ZIP format, the manifest contract,
API error parsing, upload-queue behaviour (offset reconciliation, back-off, 401, 413, checksum retry, lost
responses, Wi-Fi only, offline, restart, deleted scans), and the login, consent and uploads screens. The
integration test was run against the backend: the Dart code packaged a synthetic LiDAR walkthrough, uploaded it
through the queue, and the server reconstructed the room to within 1 mm.

The native recorders can only be exercised on a device. What was verified without one:

* The Kotlin sources compile with no warnings against Android API 35, ARCore 1.48 and the Flutter embedding.
* The Kotlin depth PNG writer's output decodes exactly in OpenCV.
* The Swift PNG writer uses the same algorithm, ported to Python and checked against OpenCV.
* The Swift sources themselves have not been compiled; that needs Xcode.
