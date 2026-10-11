# API guide

Audience: developers integrating with the Spatial Digital Twin. This includes PRD 1 (live analytics), PRD 5
(decor), custom capture tools and scripts. The complete, always-current reference is the OpenAPI UI at
`https://<server>/api/docs` (JSON at `/api/openapi.json`). This page covers authentication and the main flows.

All endpoints are under `/api/v1`. Bodies are JSON unless noted. Errors use FastAPI's shape: `{"detail": "text"}`,
`{"detail": {"code": "…", "message": "…", …}}` for errors the client can handle, or a list of validation errors
(422). Every response carries `X-Request-ID`; quote it when reporting a problem.

## Authentication

**Users** log in and send the token as a bearer header. Tokens last `SDT_ACCESS_TOKEN_MINUTES` (default 12 h), and
`POST /auth/logout-all` revokes every token of the current user.

```bash
TOKEN=$(curl -s https://twin.example.com/api/v1/auth/login \
  -H 'content-type: application/json' \
  -d '{"email":"planner@demo.local","password":"demo12345"}' | jq -r .access_token)
curl -s https://twin.example.com/api/v1/spaces -H "authorization: Bearer $TOKEN"
```

**Machines** use API keys (*Admin → API keys*, or `POST /api-keys`; the secret is shown once). Keys are
scoped (`live:ingest`, `read`, `write`, `zones:sync`) and can be bound to one space. Send them the same way:
`authorization: Bearer sdt_<prefix>_<secret>`.

Login attempts are rate-limited (10 per minute per IP and email; 429 after that).

## Capture upload (phones, tools)

The resumable protocol (create the scan, `PUT` chunks with `?offset=`, resume from `GET /scans/{id}/upload`, then
`POST /scans/{id}/complete`) and the bundle format are specified in [`CAPTURE_BUNDLE.md`](CAPTURE_BUNDLE.md).
Follow processing with `GET /scans/{id}` (`status`, `stage`, `progress`, `quality`, `error`). When the scan
reaches `review`, reviewers finish it in the web app.

## Live layer (PRD 1 → twin)

1. Register each camera once with PRD 1's id as `external_id`:
   `POST /spaces/{space_id}/cameras` `{"name": "Counter cam", "external_id": "cam-counter", "image_size": [1920, 1080]}`.
2. Calibrate it, either with four or more image↔floor point pairs:
   `POST /cameras/{id}/calibrate/manual` `{"image_points": [[u,v],…], "floor_points": [[x,y],…]}`, or, for cameras
   registered with an RTSP stream (`source: "rtsp"`), automatically: `POST /cameras/{id}/calibrate/auto` starts a
   job that estimates the camera pose and floor plane from frames of an empty period.
3. Stream detections with an API key that has the `live:ingest` scope:

```http
POST /api/v1/live/ingest
Authorization: Bearer sdt_ab12cd_…
Content-Type: application/json

{
  "space_id": "…",
  "frames": [
    {"camera_id": "cam-counter", "t": "2026-10-05T09:15:02.400Z",
     "detections": [
       {"track_id": "cam-counter-17", "foot": [812.5, 640.0], "role": "customer", "confidence": 0.91},
       {"track_id": "cam-counter-3",  "floor": [8.1, 9.3],   "role": "employee"}
     ]}
  ],
  "alerts": [{"kind": "queue_long", "message": "7 people in the order queue", "severity": "warning",
              "camera_id": "cam-counter", "foot": [700, 600]}]
}
```

The response is `{"accepted": n, "rejected": n, "unknown_cameras": [...]}`.

* `foot` is the image pixel at the person's feet (bottom centre of the box). `floor` is a position already on
  the plan in metres. `bbox` is accepted in place of `foot`.
* Limits are up to 200 frames and 500 detections per frame per request. For high rates, keep one WebSocket open
  instead: `wss://…/api/v1/live/ingest/ws?token=<api key>`, sending the same JSON per message and receiving the
  same reply.
* Nothing that identifies a person is stored. Track ids are only used to stitch positions together and for fusion
  across overlapping cameras.
* `backend/scripts/demo_live_feed.py` is a complete, runnable example.

Viewers receive the fused state at about 4 Hz on `wss://…/api/v1/live/{space_id}/ws?token=<user token or share
token>`. History is available from `GET /spaces/{id}/replay`, `/heatmap`, `/routes` and `/periods/compare`.

**Zones (bidirectional).** `GET /spaces/{id}/zones/prd1` returns each zone's floor polygon and its polygon in every
calibrated camera image. PRD 1 pushes its changes to `POST /prd1/zones` `{"space_id": "…", "zones": [...]}`; the
newer `updated_at` wins.

## Layouts, options and evaluation

| Action | Endpoint |
| --- | --- |
| Options of a twin | `GET /twins/{twin_id}/options` · create `POST /twins/{twin_id}/options` |
| Save a layout | `PUT /options/{id}/layout` `{"layout": {...}, "base_version": n, "message": "…"}`, then **409 `version_conflict`** if someone saved first (reload and reapply) |
| Evaluate (rules + metrics) | `GET /options/{id}/evaluation`, or an unsaved layout with `POST /layouts/evaluate` |
| Compare options | `POST /options/compare` `{"option_ids": [...]}` returns the diff, metric deltas, violations and a summary |
| Natural-language edit | `POST /options/{id}/nl-edit` `{"text": "add 2 tables near the window"}` returns a preview; save it to apply |
| Auto-generate options | `POST /twins/{twin_id}/options/generate` (a job) |
| Review | comments, votes, `POST /options/{id}/decision` (approval locks the option) |
| Exports | `GET /options/{id}/export/{glb\|dxf\|pdf}`, `POST /options/report` (comparison PDF) |
| Hand-off to PRD 5 | `POST /twins/{twin_id}/send-to-decor` `{"option_id": "…"}` |
| Share with clients | `POST /share-links` with view or comment rights, an expiry and optional option ids |

## Simulation

| Action | Endpoint |
| --- | --- |
| Templates and their parameters | `GET /simulation/templates` |
| Scenarios | `GET/POST /spaces/{id}/scenarios`, `PATCH /scenarios/{id}` |
| Run (N seeds) | `POST /scenarios/{id}/runs` (202), then poll `GET /runs/{run_id}` until `done` |
| Compare runs | `POST /runs/compare` returns per-KPI deltas, significance (non-overlapping ranges) and a headline |
| Calibrate against live data | `POST /runs/{run_id}/calibrate` |
| Demand from PRD 1 history | `GET /spaces/{id}/demand` |
| Ask a question | `POST /spaces/{id}/what-if` `{"text": "what if we add a barista on Saturday?", "option_id": "…"}` (optionally `scenario_id` or `template`), which runs the baseline and the variant and writes the answer |

KPIs come back as ranges (`p10`, `median`, `p90`) over the seeds. Show the range, not just the median.

## Jobs

Long operations return `202` with a job or run id. `GET /jobs/{id}` reports `status` (`queued`, `running`, `done`,
`failed`, `cancelled`), `progress`, `stage` and `error`; `POST /jobs/{id}/cancel` stops it.

## Files

Asset links in responses (`asset_urls`, exports in packages) are signed and expire (`SDT_FILE_URL_TTL_S`, default
6 h). Fetch them without headers, and request fresh ones from the owning resource when they expire.
