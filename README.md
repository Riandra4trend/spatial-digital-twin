# Spatial Digital Twin

Turn a phone walkthrough, a plain video or a handful of photos of a café, shop, warehouse or event venue into a
measured 3D twin. Edit and compare layout options on top of it, check the rules, run what-if simulations, and
overlay live, anonymous people positions from CCTV/IP cameras, looped video files, a laptop webcam, a phone browser
or PRD 1.

| Part | Path | Stack |
| --- | --- | --- |
| API, reconstruction pipeline, geometry and constraints, simulation, live layer, exports | [`backend/`](backend/) | Python 3.11+ · FastAPI · SQLAlchemy · NumPy/SciPy/Shapely · OpenCV · OR-Tools · SimPy |
| Web app: 2D/3D editor, options A/B/C, review, simulation, live and replay, admin | [`frontend/`](frontend/) | React 19 · TypeScript · Vite · three.js / react-three-fiber · Gaussian splats |
| Capture app: guided AR walkthrough and resumable upload | [`capture_app/`](capture_app/) | Flutter · ARKit (Swift) · ARCore (Kotlin) |
| Capture bundle and upload contract | [`docs/CAPTURE_BUNDLE.md`](docs/CAPTURE_BUNDLE.md) | |
| Architecture, deployment, licences | [`docs/`](docs/) | |

## Quick start (development)

Requires Python ≥ 3.11 and Node ≥ 20.19 (22 LTS recommended).

```bash
# API on :8000 (SQLite + local file storage + embedded job worker)
cd backend
python -m venv .venv && . .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
python -m app.seed                                    # demo organisation, users, 5 spaces, options, scenarios
uvicorn app.main:app --reload --port 8000

# Web app on :5173 (proxies /api, including WebSockets, to :8000)
cd frontend
npm ci
npm run dev
```

Open http://localhost:5173. Every demo account uses the password `demo12345`:

| Email | Role | Can |
| --- | --- | --- |
| `admin@demo.local` | admin | everything, users, API keys, audit |
| `manager@demo.local` | manager | spaces, scans, approve options, cameras, data deletion |
| `planner@demo.local` | planner | edit options, run simulations, export, share |
| `designer@demo.local` | designer | edit options, export |
| `tech@demo.local` | technician | upload and review scans, calibrate cameras |
| `approver@demo.local` | approver | comment, vote and approve options |
| `viewer@demo.local` | viewer | read only |

The API's interactive docs are at http://localhost:8000/api/docs. A production build of the web app
(`npm run build`) is served by the API itself at http://localhost:8000.

### Model files (recommended)

```bash
cd backend && python scripts/download_models.py     # ~135 MB, resumable, sha256-checked
```

This fetches the YOLOX-S person detector (CCTV and device cameras, people masking on CPU), the YuNet face detector
(blurring) and Depth Anything V2 Small metric-indoor (depth from one photo, CCTV auto-calibration without a GPU) into
`backend/data/models`, where the app finds them by name; no `.env` edits are needed. `--optional` adds the faster
YOLOX-Tiny, `--list` shows what is available. All are Apache-2.0 or MIT ([`docs/LICENSES.md`](docs/LICENSES.md));
*Admin › System* shows what is installed and can download them too. Without them the app still runs: cameras show
previews but count nobody, and stored frames stay hidden because nothing can blur them.

### See the real thing: sample data

Open **Samples** in the web app and pick one; it downloads the data, creates the space and runs the same pipeline a
real capture would (watch every stage in the *Pipeline Lab*). Or from `backend/`:

```bash
python -m app.samples list                       # what is available, licences, sizes, status
python -m app.samples load tum-office-video --wait
python -m app.samples load all --publish         # publish the scanned twin so Live, Simulation and the editor use it
```

| Sample | What it is | Download | Licence |
| --- | --- | --- | --- |
| `tum-office-rgbd` | A real office scanned with a depth camera, with motion-capture camera positions (TUM RGB-D fr1/room) | 782 MB | CC BY 4.0 |
| `tum-office-video` | The same walkthrough as a plain video: the app recovers motion and 3D itself; checked against ground truth | 14 MB | CC BY 4.0 |
| `tum-office-photos` | 36 sharp frames from that walk as a photo set | (same) | CC BY 4.0 |
| `cctv-tum-office` | A fixed camcorder in that office with people walking: a looping virtual CCTV camera, left uncalibrated (desks hide people's feet; calibrate it on the Cameras page) | 17 MB | CC BY 4.0 |
| `cctv-intel-studio`, `cctv-intel-aisle` | Ceiling camera over a studio, and a shop aisle with shoppers, each with a hand-made plan and an approximate preset calibration (`backend/app/samples/presets.py`) | 5 / 9 MB | CC BY 4.0 |

Downloads are cached in `backend/data/samples` (`SDT_SAMPLES_DIR`) and resume after an interruption. If you already
have TUM's `rgbd_dataset_freiburg1_room` (extracted, or the .tgz), set `SDT_SAMPLES_LOCAL_TUM` to it instead of
downloading 782 MB again. Attribution for every sample is shown in the app and in [`docs/LICENSES.md`](docs/LICENSES.md).
Loading again is safe: the space, scan or camera is reused (a failed scan is retried). The Samples page publishes a
scanned twin once it is processed (`POST /samples/{id}/load` with `{"publish": false}` keeps it in review); in the
office space the RGB-D twin stays the published one, and the video and photo twins wait in review. The video and
photo samples also get a ground-truth check: their reconstructed camera path is compared with TUM's motion capture
and the result appears in the Pipeline Lab verdict.

### Photos and videos

In a space, **Capture** takes a set of photos (20–60 overlapping shots walking around the room work best), a video
file (MP4, MOV or WebM), or records with the laptop or phone camera. The *Pipeline Lab* page then shows each stage
with its real intermediate images and ends with an honest verdict. A guided AR walkthrough with the capture app
(below) is still the most accurate way to scan.

### Cameras: CCTV, video files, this laptop, a phone

In a space, **Cameras › Add camera** offers:

* **CCTV / IP camera**: any `rtsp://`, `rtsps://`, `http(s)://` stream the server can reach (RTSP, MJPEG, HLS, MP4),
  e.g. Hikvision `rtsp://user:pass@192.168.1.64:554/Streaming/Channels/101`. LAN addresses are allowed
  (`SDT_ALLOW_PRIVATE_CAMERAS`); `localhost` only in development (`SDT_ALLOW_LOOPBACK_CAMERAS`).
* **Video file**: an uploaded clip plays on a loop as a virtual CCTV camera.
* **This device's camera**: the laptop webcam streams frames from the browser.
* **A phone**: scan the QR code with the phone. Browsers only allow the camera on HTTPS (or `localhost`), so run
  the web app on your LAN over HTTPS:

  ```bash
  cd frontend && npm run dev:lan     # https://<your-LAN-IP>:5173 with a self-signed certificate
  ```

  Open that address on the phone and accept the certificate warning (it is your own dev server), then scan the QR
  code from the laptop. The API stays on `localhost:8000`; the dev server proxies `/api` and WebSockets to it. To
  open twin files (3D assets) on the phone as well, start the API with
  `SDT_PUBLIC_BASE_URL=https://<your-LAN-IP>:5173`. On Windows, allow Node.js through the firewall on private
  networks.

Then calibrate each camera (four or more floor points clicked on the image and on the plan, or *Auto* for stream
and file cameras) and open *Live & replay*. Camera images stay on your server; only anonymous positions reach the
twin. Previews are blurred and never stored. Streams run inside the API process (`SDT_CAMERA_STREAMS=embedded`, the
default; `off` disables them), so run a single API process.

**Live layer demo without cameras.** This streams a simulated two-camera PRD 1 feed into *Kopi Senja – Kemang*;
open the space's *Live & replay* page while it runs:

```bash
cd backend && python scripts/demo_live_feed.py --base http://localhost:8000 --arrivals-per-min 20
```

**Capture app.** See [`capture_app/README.md`](capture_app/README.md). It needs a physical iPhone or ARCore phone;
start the API with `--host 0.0.0.0` and point the app at your machine's LAN address, e.g. `http://192.168.1.20:8000`.

## Deployment

```bash
cp .env.example .env              # set SDT_SECRET_KEY, POSTGRES_PASSWORD, SDT_S3_SECRET_KEY, admin bootstrap
docker compose up -d --build      # API + web app, CPU worker, PostgreSQL 17, SeaweedFS (S3)
docker compose --profile gpu up -d    # optional GPU worker (MapAnything, RF-DETR masking, gsplat)
docker compose --profile tls up -d    # optional Caddy reverse proxy with automatic HTTPS for $SDT_DOMAIN
```

[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) covers sizing, hosting in the Jakarta region (data residency under
UU PDP), backups, scaling the workers, security hardening and upgrades.

## How it fits together

```
 phone (capture_app) ──chunked, resumable upload──▶  API (FastAPI)  ◀── web app (React, three.js)
                                                     │  ▲     ▲ WebSocket: live avatars, job progress
                       PostgreSQL ◀──────────────────┤  │     │
                       S3 (SeaweedFS / AWS) ◀────────┤  │     └── PRD 1 live ingest (API keys), zone sync
                                                     ▼  │
                                     job queue (DB, or Temporal)
                                 ┌───────────────┴──────────────┐
                           CPU worker(s)                    GPU worker
              LiDAR / stereo / COLMAP reconstruction,  MapAnything, RF-DETR-Seg masking,
              structure and objects, simulation,       gsplat Gaussian splats,
              optimiser, exports, CCTV calibration     monocular depth (CCTV calibration)
```

More detail, including coordinate conventions, the pipeline stages, and how the constraint engine and simulation
work: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## PRD requirement map

| Area | Requirements | Where |
| --- | --- | --- |
| Capture: guided AR walkthrough, live guidance, scale reference, plain video, resumable upload | DT-FR-01…04 | `capture_app/`, `backend/app/api/scans.py`, `backend/app/services/uploads.py` |
| Privacy: people masking, face blurring, consent, purge of raw data | DT-FR-05 | `pipeline/masking.py`, `services/purge.py` |
| CCTV auto-import and calibration; CCTV/IP streams, looped video files and browser devices as cameras | DT-FR-06 | `live/calibration.py`, `live/homography.py`, `live/streams.py`, `api/cameras.py` |
| Real sample data (TUM RGB-D office, Intel sample videos) and model downloads | — | `samples/`, `scripts/download_models.py` |
| Floor-plan import (DXF, PDF, image, Gemini assist) | DT-FR-07 | `importers/`, `ai/floorplan.py` |
| Video-to-twin pipeline: alignment, scale, walls, doors and windows, objects, library matching, dimension report, reviewer corrections | DT-FR-10…15 | `pipeline/`, `services/dimensions.py`, review UI |
| Multi-room and multi-floor stitching, change detection | DT-FR-16, 17 | `pipeline/stitching.py`, `pipeline/change_detection.py` |
| 3D viewer: splats, mesh, cut view, orbit, walk and top-down modes | DT-FR-23 and the viewer requirements | `pipeline/splat.py`, `frontend/src/viewer/` |
| Layout editor: libraries, array tool, custom objects, constraints, NL edits, imported assets | DT-FR-32…38 | `geometry/`, `ai/nl_edit.py`, `frontend/src/editor/`, `frontend/src/plan/` |
| Options A/B/C, diff, metrics, comparison, reports, auto-generated options | DT-FR-40…46 | `api/options.py`, `geometry/diff.py`, `geometry/metrics.py`, `optimizer/layout_opt.py`, `exporters/report_pdf.py` |
| Live layer: ingest, multi-camera fusion, replay, heat maps, routes, period comparison | DT-FR-50…53 | `live/`, `api/live.py`, `frontend/src/pages/LivePage.tsx` |
| What-if simulation: templates, demand from PRD 1 history, KPIs with ranges, calibration, written summaries | DT-FR-60…65 | `sim/`, `services/simulation.py`, `ai/summaries.py` |
| Exports (glTF, DXF, PDF), share links, PRD 5 hand-off, PRD 1 zone sync, REST API | DT-FR-70…74 | `exporters/`, `api/misc.py`, `services/integrations.py` |

## Tests

```bash
cd backend && pytest -q                                  # ~4–5 min: API flows, scan pipeline on synthetic captures,
                                                         # geometry/constraints, simulation, live layer, import/export
cd frontend && npx tsc --noEmit && npx vitest run && npm run build
cd capture_app && flutter test                           # guidance, coverage, bundle format, upload queue, widgets
```

Accuracy is checked on synthetic LiDAR walkthroughs with known ground truth: room dimensions within 2 %
(typically < 1 cm), furniture within ±5 cm, door and window widths within 1 cm. On real data, the
`tum-office-rgbd` sample (Kinect depth with motion-capture poses) gives a 5.43 × 3.39 m office with a 2.89 m
ceiling in about a minute on CPU, with the walls on the scanned wall points (that room has no
tape-measured dimensions to compare with). Performance: a 3-hour café scenario over 10 seeds runs in under 5 s, and
a layout evaluation takes 0.1–0.7 s.

## Known limitations

* **Phone and GPU parts not run end to end.** The capture app's native recorders (Swift and Kotlin) and the GPU
  models (MapAnything, RF-DETR, gsplat) were not exercised on real devices or GPUs in this repository's test
  runs. The pipeline falls back automatically to LiDAR depth, then pose-based stereo, then COLMAP, and to a
  CPU point-splat preview, and the scan's quality report records which method was used.
* **Stereo fallback accuracy.** Without depth or a GPU, plain stereo from device poses is less accurate (several
  per cent). Dimensions are marked *verify* with lower confidence, and a scale reference (tape or ArUco) is
  recommended.
* **No migration tool yet.** The database schema is created automatically, and nullable columns that a newer
  version adds to an existing table are added at startup. Add Alembic before the first other schema change in a
  production deployment.
