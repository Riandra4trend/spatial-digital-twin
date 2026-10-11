# Backend

FastAPI service with the job workers. It covers the API, the video-to-twin pipeline, the geometry and constraint
engine, simulation, the live layer, imports and exports, and the Gemini helpers. See
[`../docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md) for how they fit together.

## Setup

```bash
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt               # API + CPU pipeline + tests
# GPU box (optional): install torch for your CUDA version, then
pip install -r requirements-gpu.txt               # MapAnything, RF-DETR, gsplat, Depth Anything 3
python scripts/download_models.py [--gpu]         # YuNet face detector (+ GPU checkpoints)
```

Every setting is an `SDT_*` environment variable, or lives in `backend/.env` (`app/config.py`). The development
defaults are SQLite at `./data/sdt.db`, file storage under `./data/objects`, and an embedded job worker
running in the API process.

## Run

```bash
python -m app.seed                                  # demo org, users (password demo12345), spaces, options, scenarios
uvicorn app.main:app --reload --port 8000           # API + embedded worker; docs at /api/docs
python -m app.jobs.worker --resources cpu,gpu       # separate worker (set SDT_EMBEDDED_WORKER=false on the API)
python scripts/demo_live_feed.py                    # simulated PRD 1 camera feed for the live layer
```

## Layout

```
app/
  main.py            app factory, middleware, SPA hosting (../frontend/dist)
  config.py          settings          db.py / models.py   SQLAlchemy 2 models
  security.py        passwords, JWT, roles → permissions, API keys, signed file URLs, rate limits
  storage.py         local / S3 object storage (+ LRU read cache), staging for resumable uploads
  api/               routers: auth, spaces, scans, twins, options, simulation, live, floorplans, misc
  services/          uploads, dimensions, twins, options, simulation, reports, integrations, purge, floorplans
  pipeline/          capture bundle → twin (keyframes, masking, reconstruction backends, fusion, alignment,
                     structure, objects, splats, quality, stitching, change detection, synthetic captures)
  geometry/          shapes, navigation grid, constraints, metrics, diff, array tool, placement, transforms
  sim/               discrete-event templates, demand, KPIs and ranges, comparison, calibration, movement
  live/              homographies, multi-camera fusion, WebSocket hub, analytics, CCTV calibration
  optimizer/         CP-SAT layout generation
  ai/                Gemini wrapper (privacy rules), NL edits, summaries, floor-plan reading, labels
  importers/ exporters/   DXF/PDF/image plan import; glTF, DXF, PDF plan and report export
  jobs/              DB-backed queue, worker, optional Temporal backend
  library/           object catalogue per space type
scripts/             demo_live_feed.py, download_models.py
tests/               pytest suite (fixtures in conftest.py: isolated DB and data dir, one user per role)
```

## Tests

```bash
pytest -q                     # ~4–5 min; SQLite + local storage
# Production-like: PostgreSQL + S3 (any S3 endpoint, e.g. SeaweedFS, MinIO or moto)
SDT_TEST_DATABASE_URL=postgresql+psycopg://user:pw@localhost:5432/empty_db \
SDT_STORAGE_BACKEND=s3 SDT_S3_ENDPOINT_URL=http://localhost:8333 SDT_S3_ACCESS_KEY=… SDT_S3_SECRET_KEY=… pytest -q
```

The scan tests render synthetic walkthroughs (`pipeline/synthetic.py`) with known room and furniture
dimensions. They upload them through the real resumable protocol and assert the reconstructed sizes (room ±2 %,
tables ±5 cm). The PostgreSQL run needs an **empty** database, because the fixtures create fixed test users.

## Conventions

* Plan coordinates are metres with z up and counter-clockwise rotations; layouts are validated by
  `schemas/layout.py`.
* Long work goes through `jobs.queue.enqueue(kind, payload)`. Handlers report progress through `JobContext`, and
  kinds in `GPU_KINDS` are labelled `gpu`.
* Model checkpoints must be in the licence register (`pipeline/licenses.py`) before they can load.
* Gemini is optional. Every AI feature has a deterministic fallback, and Gemini never produces dimensions or
  simulation numbers.
