# Deployment

Audience: the engineer or operator putting the Spatial Digital Twin into production. It covers the reference
single-host setup, scaling, hosting in Indonesia, security, backups, monitoring and upgrades.

## 1. Reference setup: one host, Docker Compose

Good for pilots and single-site customers (up to a few hundred scans a month).

```bash
git clone … && cd spatial-digital-twin
cp .env.example .env
#   SDT_SECRET_KEY        openssl rand -hex 32   (≥ 32 chars; startup refuses weak keys in prod)
#   POSTGRES_PASSWORD     openssl rand -hex 24
#   SDT_S3_SECRET_KEY     openssl rand -hex 24
#   SDT_PUBLIC_BASE_URL   https://twin.example.com
#   SDT_DOMAIN            twin.example.com          (for automatic HTTPS)
#   SDT_BOOTSTRAP_ADMIN_EMAIL / _PASSWORD          (first admin; remove after the first start)
docker compose --profile tls up -d --build
docker compose logs -f api            # wait for "Application startup complete"
curl https://twin.example.com/api/v1/ready
```

The stack:

| Service | Image | Role | Persistent data |
| --- | --- | --- | --- |
| `api` | `Dockerfile` | REST + WebSocket API and the web app, on port 8000 | `apidata` (upload staging) |
| `worker` | same image | CPU jobs. Also scan reconstruction while no GPU worker exists (`SDT_CPU_WORKER_RESOURCES=cpu,gpu`) | `workdata` (scratch) |
| `worker-gpu` | `Dockerfile.gpu` | GPU jobs: MapAnything, RF-DETR masking, gsplat splats (profile `gpu`) | `gpudata`, `models` (Hugging Face cache) |
| `postgres` | `postgres:17-alpine` | Database | `pgdata` |
| `seaweedfs` | `chrislusf/seaweedfs` | S3-compatible object storage (bucket created automatically) | `s3data` |
| `caddy` | `caddy:2-alpine` | TLS (Let's Encrypt), HTTP/3, proxy to `api` (profile `tls`) | `caddy_data` |

Only Caddy (80/443) or, without TLS, the API (`SDT_HTTP_PORT`) is published. PostgreSQL and SeaweedFS stay on the
internal Compose network.

Create the organisation's users in the web app (*Admin → Users*). For a demo instead, run
`docker compose exec api python -m app.seed` (accounts `*@demo.local`, password `demo12345`). **Never seed a
production database.**

### Sizing (starting points)

| Role | Start with | Notes |
| --- | --- | --- |
| API | 2 vCPU, 4 GB RAM | WebSocket fan-out for the live layer is light; simulation runs in a process pool (`SDT_SIM_MAX_WORKERS`) |
| CPU worker | 8 vCPU, 16–32 GB RAM | Reconstruction from LiDAR or ARCore depth, structure and object extraction, exports. Add replicas (`SDT_CPU_WORKERS`) for throughput |
| GPU worker | 1 × NVIDIA L4 (24 GB) or A10G, 8 vCPU, 32 GB RAM | Needed for MapAnything, which handles walkthroughs without depth, for people masking, and for photoreal splats |
| Object storage | 2 GB per scan (raw) + 0.3–1 GB per twin (assets) | Purge raw scan data after publishing (see §5) |
| PostgreSQL | 2 vCPU, 4 GB, 50 GB | Replay track points dominate growth on spaces with cameras |

When no GPU worker is deployed, scans still process: LiDAR or ARCore depth gives full accuracy, plain video
falls back to stereo or COLMAP with lower confidence, and splats become a CPU point preview. The capabilities
in use are visible at `GET /api/v1/ready`.

## 2. Scaling out

* **API replicas**: the API is stateless apart from **upload staging**. Chunks of an unfinished upload live in
  `$SDT_DATA_DIR/staging` until `/complete` moves them to object storage. With more than one replica, either
  mount a shared filesystem at `/data` (Filestore / EFS / NFS) or enable session affinity on `/api/v1/scans/*`.
  The live-layer hub keeps per-space state in memory, so live ingest and WebSockets for a space must reach the
  same replica (route by space id or run a single replica for the live layer).
* **Workers**: add replicas freely. Jobs are claimed atomically, a heartbeat detects dead workers, and their jobs
  are requeued after `SDT_JOB_STALE_AFTER_S` (default 15 min). Use `--resources cpu` / `--resources gpu` to dedicate
  machines.
* **Temporal** (optional): with `SDT_JOB_BACKEND=temporal` and `SDT_TEMPORAL_HOST`, run workers with
  `python -m app.jobs.worker --temporal --resources …`. Use it when you already operate Temporal or need its
  visibility and retries. The database queue is enough for most deployments.
* **Managed services**: point `SDT_DATABASE_URL` at Cloud SQL or RDS for PostgreSQL
  (`postgresql+psycopg://…`), and `SDT_S3_ENDPOINT_URL` / keys at AWS S3, or at Google Cloud Storage through its
  S3-compatible XML API with HMAC keys.

## 3. Hosting in Indonesia (data residency)

Scans show the inside of customers' premises and can show people. Treat them as personal data under
**UU No. 27/2022 (Personal Data Protection, UU PDP)**:

* Run the database, object storage and workers in a Jakarta region: **Google Cloud `asia-southeast2`** or **AWS
  `ap-southeast-3`**. Set `SDT_HOSTING_REGION` and `SDT_S3_REGION` accordingly; the region is reported by
  `/api/v1/ready` for audits.
* People are masked and faces blurred **before** frames are stored or analysed; the twin never contains identities.
  Camera images stay on your server; only anonymous positions reach the twin. Previews are blurred and never stored.
* Every scan requires the space owner's consent (`owner_consent`, plus a checklist in the capture app). Private
  homes get extra safeguards.
* **Gemini**: requests are processed by Google outside the region. Use the paid tier (`SDT_GEMINI_TIER=paid`), where
  content is not used for training, and record it in your processing register. Or leave `SDT_GEMINI_API_KEY`
  empty: every feature has a deterministic fallback.
* Data-subject and customer requests: deleting a space with `purge=true` removes all of its scans, assets and
  replay data, and purging a single scan removes its raw video and frames (§5).

## 4. Security checklist

- [ ] HTTPS only (Caddy profile or your load balancer). `SDT_PUBLIC_BASE_URL` uses `https://`.
- [ ] `SDT_ENV=prod` (the images default to it). Startup refuses a weak `SDT_SECRET_KEY` and non-commercial models.
- [ ] Secrets live in `.env` with permissions 600, or in your secret manager, never in the image or Git.
- [ ] `SDT_CORS_ORIGINS` contains only your web origin (Compose derives it from `SDT_PUBLIC_BASE_URL`).
- [ ] Bootstrap admin variables are removed after the first start, and admins have strong passwords.
- [ ] API keys for PRD 1 use the narrowest scope (`live:ingest`, optionally bound to a space) and are rotated
      every 90 days (*Admin → API keys*; a key is shown once).
- [ ] PostgreSQL and S3 ports are not published. The host firewall allows only 80/443 (and SSH from an admin
      network).
- [ ] OS and image updates are applied monthly (`docker compose pull && docker compose up -d --build`).
- [ ] The audit log (*Admin → Audit*) is reviewed. Ship container logs to your log platform; every response
      carries `X-Request-ID` for tracing.

## 5. Data lifecycle and backups

* **Raw scan data** (video, depth, frames): after a twin is published, purge it per scan (*Space → Scans → Delete
  data*, `DELETE /api/v1/scans/{id}`) unless the customer wants re-processing. Twin assets (mesh, splats,
  thumbnails) stay.
* **Spaces**: deleting with `purge=true` removes everything for that space from the database and object storage.
* **Backups**:
  - PostgreSQL: a nightly `pg_dump` (`docker compose exec postgres pg_dump -U sdt -Fc sdt > sdt-$(date +%F).dump`),
    or point-in-time recovery on a managed database. Keep 30 days.
  - Object storage: bucket versioning or replication to a second bucket in the same country. SeaweedFS can
    replicate with `weed filer.sync`, and the `s3data` volume can be snapshotted.
  - Test a restore every quarter: restore the dump into a fresh stack, point it at the bucket, and open a twin.

## 6. Monitoring

| Check | How |
| --- | --- |
| Liveness | `GET /api/v1/health` (Docker health check) |
| Readiness | `GET /api/v1/ready`: database round-trip, pipeline capabilities (GPU, models, COLMAP), region |
| Jobs | *Admin → Jobs* in the web app. Watch queued age and failures; failed scans show a readable error |
| Slow requests | The API logs a warning above 2 s |
| Storage | Free space on volumes and bucket growth (alert at 80 %) |
| AI | `GET /api/v1/ai/status`: Gemini configured, tier, rate limiting |

## 7. Upgrades

```bash
git pull
docker compose build --pull
docker compose up -d          # API first (health-checked), then the workers restart
```

The schema is created automatically on startup (`create_all`). There is **no migration tool yet**. Before the
first release that changes existing tables, add Alembic, back up the database, and run the migration before
starting the new API.

## 8. Integrations

* **PRD 1 (live analytics)**: create an API key with the `live:ingest` scope for the space and give it to PRD 1.
  Calibrate each camera once (*Live & replay → Cameras*: manual point pairs, or auto-calibration from an
  empty-period frame). Set `SDT_PRD1_API_URL` / `SDT_PRD1_API_KEY` to pull arrival history for simulation
  demand and to sync zones both ways. `backend/scripts/demo_live_feed.py` shows the ingest format.
* **PRD 5 (decor visualiser)**: set `SDT_DECOR_API_URL` / `SDT_DECOR_API_KEY`. Venues are then handed over from the
  editor (*Export → Send to Decor Visualizer*). Without the URL, the same action downloads a `venue-package.json`
  to import manually.
* **Capture app**: distribute it through TestFlight or Play internal testing, or through your MDM. Users enter the
  public server address.
