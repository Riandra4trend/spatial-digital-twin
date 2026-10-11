# Architecture

Audience: engineers working on or operating the Spatial Digital Twin. It explains how the pieces fit together.
The code is the reference for details, so each section names the modules to read.

## Components

| Component | Responsibility | Key modules |
| --- | --- | --- |
| **API** (FastAPI) | Auth, roles, spaces, scans and uploads, twins and review, options, simulation, live ingest and WebSockets, exports, share links, audit | `backend/app/main.py`, `app/api/*`, `app/services/*` |
| **Job queue** | Long-running work: scan processing, splats, stitching, CCTV calibration, simulation runs, option generation, exports | `app/jobs/queue.py`, `worker.py`, `temporal_backend.py` |
| **Pipeline** | Video and poses (and depth) → measured, editable twin | `app/pipeline/*` |
| **Geometry engine** | Layout model, collisions, navigation grid, constraint rules, metrics, diff, placement | `app/geometry/*`, `app/schemas/layout.py` |
| **Simulation** | Discrete-event what-if scenarios with seeds → ranges, calibration against observed data | `app/sim/*`, `app/services/simulation.py` |
| **Live layer** | Ingest anonymous detections from PRD 1, image→floor homographies, fusion across cameras, replay and analytics | `app/live/*`, `app/api/live.py` |
| **AI helpers** | Gemini for language and vision proposals only, each with a deterministic fallback | `app/ai/*` |
| **Web app** | Plan (SVG) and 3D (three.js) editor, review, compare, simulation, live and replay, admin | `frontend/src/*` |
| **Capture app** | Guided ARKit/ARCore walkthrough with a resumable upload queue | `capture_app/` |

Storage:

* **PostgreSQL** (SQLite in development) holds the relational state; layouts and reports are JSON (JSONB on
  PostgreSQL).
* **S3-compatible object storage** (SeaweedFS, AWS S3, or the local filesystem in development) holds videos, depth
  archives, point clouds, meshes, splats, thumbnails, exports and replay data. The browser and the phone never
  read storage directly: the API issues HMAC-signed, expiring `/api/v1/files/{key}` URLs
  (`security.sign_file_key`).

## Data model

`Organization` → `User` (role) and `ApiKey` (scoped: `live:ingest`, `read`, `write`, `zones:sync`).

`Space` → `Scan` (upload, processing state, quality report) → `Twin` (versioned layout + assets + dimension report;
`TwinObject` holds the per-object review state; `TrainingSample` holds reviewer corrections for retraining).

`Space` → `Option` (A/B/C…) → `OptionVersion` (immutable layout snapshots, optimistic concurrency), plus
`Comment`, `Vote`, `OptionDecision` (approval), `Measurement` and `ShareLink`.

`Space` → `Scenario` → `SimulationRun` (aggregated results). `Space` → `Camera` (homography) → `TrackPoint`
(replay) and `LiveAlert`.

`Job` (queue), `AuditLog` (who did what), `FloorPlanImport`, `Asset` (imported 3D models and custom items).

## Coordinate conventions

* **Plan frame**: metres, **z up**, rotations counter-clockwise in radians. Every layout, metric, constraint and
  export uses it.
* **Capture frame** (ARKit/ARCore): world +Y up; camera-to-world poses use OpenGL camera axes and are stored
  column-major. The backend converts them with `T_cv = T_gl · diag(1, −1, −1, 1)` and aligns the result to the
  plan frame using gravity, the floor and ceiling planes, and a Manhattan yaw (`pipeline/align.py`).
* **three.js**: plan `(x, y, z)` maps to `(x, z, −y)`, and an object's `rotation` maps to `rotation.y`. Plan-frame
  assets such as splats and point clouds sit under a group rotated −π/2 about x (`frontend/src/viewer/coords.ts`).

## Scan → twin pipeline

The bundle contract and the upload protocol are in [`CAPTURE_BUNDLE.md`](CAPTURE_BUNDLE.md). After
`POST /scans/{id}/complete` the server verifies the sizes and SHA-256 checksums, probes the video, validates
`frames.jsonl`, `depth.zip` and the manifest, then queues `scan.process` (`pipeline/run.py`):

1. **Keyframes**: chosen by sharpness, pose spacing and optical flow; frames with limited tracking are dropped
   (`pipeline/frames.py`).
2. **Privacy**: people are masked (RF-DETR-Seg, on GPU) so they don't become ghost geometry, and faces are blurred
   (YuNet) in every stored frame (`pipeline/masking.py`).
3. **Metric reconstruction**, first available wins (`pipeline/reconstruction/select.py`): **MapAnything**
   (Apache-2.0 checkpoint only, GPU) → **LiDAR/ARCore depth** → **pose-based SGBM stereo** with left-right
   consistency → **COLMAP/GLOMAP**. The quality report records the method and every fallback tried.
4. **Fusion**: multi-view point fusion and a narrow-band TSDF mesh (`pipeline/fusion.py`).
5. **Alignment and scale**: gravity, floor and ceiling, Manhattan yaw; scale from the reference distance, ArUco
   marker, device poses, LiDAR, or a camera-height prior, in that order of preference (`pipeline/align.py`).
6. **Structure**: walls from the top-of-wall band, floor outline (flood fill clipped by wall lines, Manhattan
   regularisation, sub-centimetre edge refinement), doors and windows from gap profiles with an occlusion check,
   columns, partitions and stairs (`pipeline/structure.py`).
7. **Objects**: 2.5D height map, watershed with neck-merging, wall snapping, normal-aware removal of wall points,
   detector votes. Results are matched to the space-type library so they become editable items
   (`pipeline/objects3d.py`, `library/catalog.py`).
8. **Assets and report**: point cloud, mesh, thumbnails, and a dimension report with a confidence and a *verify*
   flag per value (`services/dimensions.py`). A follow-up `twin.splat` GPU job trains Gaussian splats with gsplat,
   or writes a CPU point-splat preview when no GPU is available (`pipeline/splat.py`).
9. **Review**: the twin is created in `review` status. Reviewers fix labels, sizes and walls in the web app
   (corrections become `TrainingSample`s), then publish it as the as-built baseline option.

Extra rooms and floors are stitched in by a rough transform from the UI that ICP then refines
(`pipeline/stitching.py`). A newer scan or a CCTV snapshot can be diffed against the twin to flag moved, added
and removed objects (`pipeline/change_detection.py`).

## Layout model and geometry engine

A layout (`schemas/layout.py`) holds levels, walls, openings (doors, windows, gaps; exits and entrances), rooms,
columns, stairs, zones, key points, objects (library id, footprint, height, rotation, seats), routes, constraint
settings, materials and metadata. Pydantic validates ids, references and limits.

`geometry/context.py` builds the derived geometry once per evaluation:

* **Navigation grid**: clearance comes from a Euclidean distance transform, and a 16-connected Dijkstra search
  runs on the walkable floor. Door gaps act as route sources and sinks, and a landing outside each exterior door
  counts as walkable. Doors at least 0.80 m wide get a small clearance bonus, so that a 0.85 m door passes the
  wheelchair check and a 0.70 m door does not.
* **Constraint rules** (`geometry/constraints.py`), with thresholds per space type: collisions (chairs may tuck
  under tables), objects inside walls or off the floor, minimum aisle widths, clearance in front of and behind
  doors and exits, a wheelchair route from the entrance to the key points, exit count and width against
  occupancy, and capacity.
* **Metrics** (`geometry/metrics.py`): seats and capacity, free and occupied floor area, walking distances and
  routes between key points, sightline coverage, and SFPE egress time.

Each **option** saves an immutable `OptionVersion`. Saves send the base version, and a concurrent edit returns
409 rather than overwriting. Comparing options combines the diff (`geometry/diff.py`), metric deltas, rule
violations and a written summary (`ai/summaries.py`, deterministic unless Gemini is configured). The optimiser
(`optimizer/layout_opt.py`, OR-Tools CP-SAT) proposes options that meet the constraints for goals such as "most
seats" or "widest aisles".

## Simulation

`app/sim` provides SimPy templates for café service, retail checkout, event arrival and warehouse picking.
Customers walk the navigation-grid routes of the selected option, demand comes from a rate table, a time window
or PRD 1 history, and staffing is defined per shift. Each scenario runs N seeds in a process pool, and every KPI
is reported as a **p10–p90 range with the median as the headline**. Per-minute bands, Fruin level-of-service
hotspots and heat maps are aggregated across seeds. Comparisons flag a change as *significant* only when the
seed ranges do not overlap. Calibration compares the simulated baseline with the observed live data and suggests
parameter changes. A natural-language what-if question ("what if we add a barista and two tables?") becomes
option edits plus scenario changes, and the answer is written from the numbers.

## Live layer

PRD 1 pushes anonymous foot points per camera with an API key that has the `live:ingest` scope. Each camera's
homography maps image points to the floor (calibrated manually with four or more point pairs, or automatically
from an empty-period frame using monocular depth). Detections of the same person from overlapping cameras are
fused within `SDT_LIVE_FUSION_RADIUS_M`. The hub broadcasts avatars over WebSocket at
`SDT_LIVE_BROADCAST_HZ` (about 4 Hz) and stores track points for replay, heat maps, the most-used routes,
period comparison and observed metrics.

The API can also read cameras itself (`SDT_CAMERA_STREAMS=embedded`): CCTV/IP streams (RTSP, HTTP MJPEG/HLS/MP4),
uploaded videos looped as virtual CCTV, and laptop or phone browsers that push frames over a WebSocket. A YOLOX
person detector finds people, a tracker keeps their ids, and the foot points go through the same homography and
fusion. Camera images stay on your server; only anonymous positions reach the twin. Previews are blurred and never
stored.

## Jobs

The default backend is the database. Workers claim jobs atomically (`UPDATE … WHERE status='queued'`),
heartbeat while they run, and a job whose heartbeat stops is requeued or failed after `SDT_JOB_STALE_AFTER_S`.
Failure hooks mark the scan or option failed with a readable error. Jobs are labelled `cpu` or `gpu`; workers
choose which labels they take (`--resources`). A CPU-only deployment runs `cpu,gpu`, and the pipeline then
falls back to CPU methods. Setting `SDT_JOB_BACKEND=temporal` runs the same handlers as Temporal activities.

## Real sample data

`app/samples` turns public datasets into ready-made spaces (`POST /samples/{id}/load`, or
`python -m app.samples load`). A `samples.load` job downloads the files once (resumable, sha256-checked, cached in
`SDT_SAMPLES_DIR`), converts them (TUM RGB-D → capture bundle; walkthrough → video + photo set), finds or creates the
demo space by name and then makes scans the way an upload does (same file rules and probes, raw files in storage, a
`scan.process` job) or `file` cameras that loop a CCTV clip (with a hand-made plan and approximate calibration for
the Intel clips, `samples/presets.py`). What a sample created is recorded in `space.settings["sample"]`, so loading
again reuses it. A second `samples.load` job (step `finish`, priority 200 so a worker runs it after the scan) compares
the reconstructed camera path with TUM's motion capture (`scan.quality["ground_truth"]`, Sim(3) ATE, also added to
the Lab verdict) and publishes the twin when asked. If it is claimed while the scan is still queued behind it, it
re-queues itself instead of blocking the worker. `models.download` installs the optional model files into
`data_dir/models`, where the detectors find them without a restart.

## AI usage rules

Gemini is optional. It never computes sizes and never runs simulations. It only maps language to editor
functions, proposes walls from a floor-plan image, writes summaries from metrics JSON, and suggests labels for
masked crops. Images go to Gemini only after people are masked and faces blurred. Spaces flagged as private homes
never use the free tier, whose content may be used for training. Without a key, rule-based English and
Indonesian parsing and deterministic summaries take over.

## Security

* Passwords use PBKDF2-SHA256. Tokens are JWTs, and a server-side token version supports *log out everywhere*.
  Login is rate-limited (10 per minute per IP and email).
* Permissions are per role (`security.ROLE_PERMISSIONS`). API keys are scoped and optionally tied to one space,
  and only their hash is stored. Share links are hashed tokens with an expiry and view or comment rights.
* Files are served only through signed, expiring URLs. Uploads are bounded (chunk size, total size, video
  length), and zip entries are checked for path traversal.
* Security-relevant and mutating actions (logins, uploads, publishing, option saves and decisions, deletions,
  API-key and user changes) are written to the audit log. Raw scan data can be purged per scan or per space
  (`services/purge.py`).
* Responses carry `X-Request-ID`, `nosniff`, `SAMEORIGIN` and a strict referrer policy. Unhandled errors return
  only the request id.
* In `prod`, startup refuses an insecure `SDT_SECRET_KEY` and refuses non-commercial model checkpoints
  (`config.validate_for_runtime`, `pipeline/licenses.py`).
