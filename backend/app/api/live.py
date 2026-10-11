from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import audit
from ..db import SessionLocal, get_db
from ..live import analytics
from ..live.homography import floor_to_image
from ..live.hub import hub, load_live_layout
from ..live.ingest import CameraGeom, floor_points, project, publish
from ..models import Camera, LiveAlert
from ..schemas.api import IngestBatch
from ..security import Principal, get_principal, require, resolve_principal
from .deps import space_or_404, unprocessable

router = APIRouter(tags=["live"])
log = logging.getLogger("sdt.live.api")


# ------------------------------------------------------------------------------------------- ingest
def _camera_index(db: Session, space_id: str) -> dict[str, Camera]:
    idx = {}
    for c in db.scalars(select(Camera).where(Camera.space_id == space_id)):
        idx[c.id] = c
        if c.external_id:
            idx[c.external_id] = c
    return idx


def process_batch(db: Session, p: Principal, batch: IngestBatch) -> dict:
    space = space_or_404(db, p, batch.space_id)
    cams = _camera_index(db, space.id)
    geoms = {c.id: CameraGeom.from_camera(c) for c in cams.values()}
    sp = hub.space(space.id)
    accepted = rejected = 0
    unknown: set[str] = set()
    for fr in batch.frames:
        cam = cams.get(fr.camera_id)
        if cam is None:
            unknown.add(fr.camera_id)
            rejected += len(fr.detections)
            continue
        geom = geoms[cam.id]
        items, bad = project(geom, [d.model_dump() for d in fr.detections])
        publish(geom, items, fr.t.timestamp())  # PRD 1 sends capture times; the hub corrects clock skew
        accepted += len(items)
        rejected += bad
    for a in batch.alerts:
        x = y = None
        cam = cams.get(a.camera_id) if a.camera_id else None
        if a.floor is not None:
            x, y = a.floor
        elif a.foot is not None and cam is not None:
            fx, fy = floor_points(geoms[cam.id], [a.foot])[0]
            if fx == fx:  # not NaN: the camera is calibrated and the point is plausible
                x, y = float(fx), float(fy)
        row = LiveAlert(space_id=space.id, t=a.t or datetime.now(timezone.utc), kind=a.kind, message=a.message,
                        severity=a.severity, x=x, y=y, camera_id=cam.id if cam else None, external_id=a.external_id)
        db.add(row)
        db.flush()
        sp.add_alert({"id": row.id, "kind": a.kind, "message": a.message, "severity": a.severity, "x": x, "y": y,
                      "t": row.t.isoformat()})
    db.commit()
    return {"accepted": accepted, "rejected": rejected, "unknown_cameras": sorted(unknown)}


@router.post("/live/ingest")
def ingest(batch: IngestBatch, p: Principal = Depends(require("live:ingest")), db: Session = Depends(get_db)) -> dict:
    """PRD 1 pushes per-camera detections (image foot points or floor positions) and alerts."""
    return process_batch(db, p, batch)


@router.websocket("/live/ingest/ws")
async def ingest_ws(ws: WebSocket) -> None:
    await ws.accept()
    with SessionLocal() as db:
        try:
            p = resolve_principal(ws, db, ws.query_params.get("token"))  # type: ignore[arg-type]
            p.require("live:ingest")
        except HTTPException as e:
            await ws.close(code=4401, reason=str(e.detail))
            return
    try:
        while True:
            raw = await ws.receive_text()
            try:
                batch = IngestBatch.model_validate_json(raw)
            except ValidationError as e:
                await ws.send_json({"error": "invalid batch", "detail": json.loads(e.json())[:5]})
                continue

            def _run() -> dict:
                with SessionLocal() as db2:
                    return process_batch(db2, p, batch)

            try:
                result = await asyncio.to_thread(_run)
            except HTTPException as e:
                result = {"error": e.detail}
            await ws.send_json(result)
    except WebSocketDisconnect:
        return


@router.websocket("/live/{space_id}/ws")
async def live_ws(ws: WebSocket, space_id: str) -> None:
    """Viewer stream: anonymous avatars, queues, occupied tables, heat and alerts ~4×/s."""
    await ws.accept()
    with SessionLocal() as db:
        try:
            p = resolve_principal(ws, db, ws.query_params.get("token"))  # type: ignore[arg-type]
            if p.share is None:
                p.require("live:view")
            space_or_404(db, p, space_id)
        except HTTPException as e:
            await ws.close(code=4403, reason=str(e.detail))
            return
    q = hub.subscribe(space_id)
    hub.start()
    try:
        await ws.send_json(await asyncio.to_thread(hub.space(space_id).snapshot))
        while True:
            snap = await q.get()
            await ws.send_json(snap)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        hub.unsubscribe(space_id, q)


@router.get("/spaces/{space_id}/live")
def live_snapshot(space_id: str, p: Principal = Depends(require("live:view")), db: Session = Depends(get_db)) -> dict:
    space_or_404(db, p, space_id)
    return hub.space(space_id).snapshot()


# ------------------------------------------------------------------------------------------- replay & analytics
def _period(start: datetime, end: datetime) -> tuple[datetime, datetime]:
    if end <= start:
        raise unprocessable("end must be after start")
    return start, end


@router.get("/spaces/{space_id}/replay")
def get_replay(space_id: str, start: datetime, end: datetime, step: float = 1.0,
               p: Principal = Depends(require("live:view")), db: Session = Depends(get_db)) -> dict:
    space_or_404(db, p, space_id)
    try:
        return analytics.replay(db, space_id, *_period(start, end), step_s=step)
    except ValueError as e:
        raise unprocessable(str(e)) from None


@router.get("/spaces/{space_id}/heatmap")
def get_heatmap(space_id: str, start: datetime, end: datetime, cell: float = 0.5, role: str | None = None,
                p: Principal = Depends(require("live:view")), db: Session = Depends(get_db)) -> dict:
    space_or_404(db, p, space_id)
    if not 0.1 <= cell <= 5:
        raise unprocessable("cell must be between 0.1 and 5 m")
    try:
        return analytics.heatmap(db, space_id, *_period(start, end), cell=cell, role=role)
    except ValueError as e:
        raise unprocessable(str(e)) from None


@router.get("/spaces/{space_id}/routes")
def get_routes(space_id: str, start: datetime, end: datetime, p: Principal = Depends(require("live:view")),
               db: Session = Depends(get_db)) -> dict:
    space_or_404(db, p, space_id)
    try:
        return analytics.routes(db, space_id, *_period(start, end), load_live_layout(space_id))
    except ValueError as e:
        raise unprocessable(str(e)) from None


@router.get("/spaces/{space_id}/periods/compare")
def compare_periods(space_id: str, a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime,
                    p: Principal = Depends(require("live:view")), db: Session = Depends(get_db)) -> dict:
    space_or_404(db, p, space_id)
    try:
        return analytics.compare_periods(db, space_id, _period(a_start, a_end), _period(b_start, b_end),
                                         load_live_layout(space_id))
    except ValueError as e:
        raise unprocessable(str(e)) from None


@router.get("/spaces/{space_id}/alerts")
def list_alerts(space_id: str, limit: int = 100, p: Principal = Depends(require("live:view")),
                db: Session = Depends(get_db)) -> list[dict]:
    space_or_404(db, p, space_id)
    rows = db.scalars(select(LiveAlert).where(LiveAlert.space_id == space_id).order_by(LiveAlert.t.desc())
                      .limit(min(limit, 1000)))
    return [{"id": r.id, "t": r.t.isoformat(), "kind": r.kind, "message": r.message, "severity": r.severity,
             "x": r.x, "y": r.y, "camera_id": r.camera_id, "acknowledged": r.acknowledged_at is not None} for r in rows]


@router.post("/alerts/{alert_id}/ack")
def ack_alert(alert_id: str, p: Principal = Depends(require("live:view")), db: Session = Depends(get_db)) -> dict:
    a = db.get(LiveAlert, alert_id)
    if a is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "alert not found")
    space_or_404(db, p, a.space_id)
    a.acknowledged_at = datetime.now(timezone.utc)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------------------------------- PRD 1 zone sync
@router.get("/spaces/{space_id}/zones/prd1")
def export_zones(space_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> dict:
    """Zones in PRD 1's format: floor polygons plus each calibrated camera's image polygon (DT-FR-73)."""
    if not (p.can("zones:sync") or p.can("live:view")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "missing permission")
    space_or_404(db, p, space_id)
    layout = load_live_layout(space_id)
    if layout is None:
        return {"zones": []}
    cams = list(db.scalars(select(Camera).where(Camera.space_id == space_id)))
    out = []
    for z in layout.zones:
        per_cam = []
        for c in cams:
            calib = c.calibration or {}
            H = calib.get("homography")
            if H is None or not c.image_size:
                continue
            img = floor_to_image(H, z.polygon)
            w, h = c.image_size
            fitted = calib.get("image_size")
            if fitted and tuple(fitted) != tuple(c.image_size):  # homography fitted at another resolution
                img = img * [w / fitted[0], h / fitted[1]]
            if ((img[:, 0] >= -w) & (img[:, 0] <= 2 * w) & (img[:, 1] >= -h) & (img[:, 1] <= 2 * h)).all():
                per_cam.append({"camera_id": c.external_id or c.id, "polygon": img.round(1).tolist()})
        out.append({"id": z.prd1_zone_id or z.id, "local_id": z.id, "name": z.name, "kind": z.kind,
                    "floor_polygon": [list(pt) for pt in z.polygon], "cameras": per_cam, "updated_at": z.updated_at})
    return {"space_id": space_id, "zones": out}


@router.post("/prd1/zones")
def import_zones(body: dict, request: Request, p: Principal = Depends(require("zones:sync")),
                 db: Session = Depends(get_db)) -> dict:
    """PRD 1 pushes zone changes; newer ``updated_at`` wins (bidirectional sync, DT-FR-73)."""
    from ..services.integrations import merge_prd1_zones

    space = space_or_404(db, p, str(body.get("space_id", "")))
    zones = body.get("zones")
    if not isinstance(zones, list):
        raise unprocessable("zones must be a list")
    result = merge_prd1_zones(db, space, zones, _camera_index(db, space.id))
    audit(db, "zones.sync_in", principal=p, request=request, target_type="space", target_id=space.id,
          space_id=space.id, details=result)
    return result

