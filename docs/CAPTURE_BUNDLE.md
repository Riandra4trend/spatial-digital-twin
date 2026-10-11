# Capture bundle & upload protocol (v1)

This is the contract between the capture app (`capture_app/`, Flutter + ARKit/ARCore), the web
uploader and the backend reconstruction pipeline (`backend/app/pipeline`). DT-FR-01…05.

## 1. Files in a scan

| File | Required | Description |
| --- | --- | --- |
| `manifest.json` | phone capture: yes · plain upload: no | Device, video, pose and scale-reference metadata (below). Also sent inline when the scan is created. |
| `video.mp4` / `video.mov` | yes | H.264 or HEVC. Any resolution ≥ 640 px on the short side. Plain uploads (DT-FR-04) send only this file. |
| `frames.jsonl` | phone capture: yes | One JSON object per recorded AR frame (see §3). |
| `depth.zip` | only if depth exists | `depth/NNNNNN.png` (16-bit, millimetres, 0 = invalid) and optional `depth/NNNNNN_conf.png` (8-bit: 0 low, 1 medium, 2 high). |

## 2. `manifest.json`

```json
{
  "format": "sdt-capture",
  "version": 1,
  "platform": "ios",
  "app_version": "1.0.0",
  "device": { "model": "iPhone15,3", "os": "iOS 19.1", "has_lidar": true, "has_depth_api": true },
  "started_at": "2026-10-04T08:12:03Z",
  "duration_s": 287.4,
  "video": { "file": "video.mp4", "width": 1920, "height": 1440, "fps": 30, "codec": "h264" },
  "pose_convention": "opengl",
  "pose_layout": "column_major_4x4",
  "world_up": "+y",
  "depth": { "available": true, "width": 256, "height": 192, "units": "mm", "source": "lidar", "every_nth_frame": 3 },
  "scale_reference": null,
  "coverage": { "covered_m2": 212.5, "explored_extent_m2": 251.0, "coverage_ratio": 0.85, "loops": 2 },
  "quality": { "avg_speed_mps": 0.42, "fast_motion_events": 3, "tracking_limited_s": 2.1 },
  "consent": { "owner_consent": true, "captured_by": "user-id", "notes": "" }
}
```

* `pose_convention: "opengl"` — ARKit and ARCore both use camera axes +X right, +Y up, −Z forward, and a
  gravity-aligned world with +Y up. The backend converts to OpenCV camera axes (+X right, +Y down, +Z forward)
  with `T_cv = T_gl · diag(1, −1, −1, 1)`.
* `pose_layout: "column_major_4x4"` — the 16 numbers are a camera-to-world matrix in column-major order
  (`simd_float4x4` on iOS, `Pose.toMatrix()` on Android both produce this).
* `scale_reference` (DT-FR-03) is one of:
  * `null` — automatic scale (device poses / LiDAR / model estimate);
  * `{"type": "distance", "p1": [x,y,z], "p2": [x,y,z], "meters": 4.25, "label": "counter length"}` — two points
    tapped in AR (AR world coordinates) and the tape-measured distance between them;
  * `{"type": "aruco", "dictionary": "DICT_4X4_50", "marker_id": 0, "size_m": 0.20}` — printed marker in view.

## 3. `frames.jsonl`

One line per AR frame that was written to the video (the i-th line describes the i-th encoded video frame):

```json
{"i": 0, "t": 0.0, "ts": 18231.402, "pose": [16 floats], "intrinsics": [fx, fy, cx, cy],
 "image_size": [1920, 1440], "tracking": "normal", "depth": "depth/000000.png", "depth_conf": "depth/000000_conf.png"}
```

* `i` — 0-based index of the frame in the video stream; `t` — presentation time in seconds from the start of the video.
* `ts` — device AR timestamp (seconds, monotonic).
* `intrinsics` — pinhole intrinsics in **video pixel coordinates** (`image_size` = the encoded frame size, sensor
  orientation, i.e. landscape). If the video is rotated for display, the rotation is stored only as container
  metadata; frames are processed in sensor orientation.
* `tracking` — `normal` | `limited` | `not_available`; optional `tracking_reason` (`excessive_motion`,
  `insufficient_features`, `initializing`, `relocalizing`). Frames that are not `normal` are ignored for geometry.
* `depth`, `depth_conf` — present only on frames that have a depth map in `depth.zip`.

## 4. Upload protocol (resumable)

All endpoints are under `/api/v1` and need `Authorization: Bearer <token>` (from `POST /auth/login`).

1. **Create the scan** — `POST /spaces/{space_id}/scans`

   ```json
   {"kind": "phone_capture", "manifest": { … }, "owner_consent": true,
    "files": [{"name": "video.mp4", "size": 512000000, "sha256": "…optional…"},
              {"name": "frames.jsonl", "size": 4100000}, {"name": "depth.zip", "size": 90000000},
              {"name": "manifest.json", "size": 2100}]}
   ```

   `kind` is `phone_capture` (app) or `video_upload` (plain MP4/MOV, DT-FR-04, only `video.mp4`/`video.mov`).
   Response `201`: `{"scan": {…}, "upload": {"chunk_size": 8388608, "files": [{"name", "size", "received": 0}]}}`.
   `owner_consent` must be `true` (privacy: the space owner consents to every scan) — otherwise `422`.

2. **Send chunks** — `PUT /scans/{scan_id}/files/{name}?offset={bytes_already_sent}` with
   `Content-Type: application/octet-stream` and up to `chunk_size` bytes in the body.
   * `200 {"name", "size", "received", "complete"}` — chunk appended.
   * `409 {"detail": {"code": "offset_mismatch", "received": n}}` — resume from `n`.
   * `413` — chunk larger than `chunk_size` or file larger than the declared size.

3. **Resume after a crash / network loss** — `GET /scans/{scan_id}/upload` returns the `received` count per file.

4. **Finish** — `POST /scans/{scan_id}/complete`. The server verifies sizes (and SHA-256 when given), validates
   the manifest, and queues the reconstruction job. Response: the scan (`status: "queued"`).

5. **Track processing** — `GET /scans/{scan_id}` → `status` (`uploading`, `queued`, `processing`, `review`,
   `failed`, `cancelled`), `stage`, `progress` (0–1), `quality` and `error`.

## 5. Capture guidance rules (DT-FR-02)

The app shows these prompts while recording; the same thresholds are re-checked server-side in the quality report.

| Condition | Prompt |
| --- | --- |
| Linear speed > 0.8 m/s or angular speed > 60°/s for 0.5 s | "Slow down" |
| Tracking `limited` (excessive motion / few features) | "Move slower and point at textured areas" |
| Explored floor cells (0.5 m grid) not seen from ≥ 2 viewpoints | Highlighted red on the coverage mini-map |
| A corner of the explored extent never viewed within 3 m | "Cover the corners" |
| Coverage ratio < 0.8 or the path never returned within 1.5 m of the start after > 60 s | "Do a second loop" |
| Recording < 30 s | "Keep scanning" (stop disabled) |
| Low light (ARKit ambient intensity < 250 lm / ARCore pixel intensity < 0.2) | "Turn on more lights" |
