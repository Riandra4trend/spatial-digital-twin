"""Measurements, share links, exports, signed files, jobs, audit, training data and health."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse, Response
from shapely.geometry import Polygon
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..db import get_db
from ..geometry.shapes import as_polygonal, object_footprint
from ..jobs.queue import cancel as cancel_job
from ..models import AuditLog, Job, Measurement, ShareLink, Space, TrainingSample, Twin, User
from ..schemas.api import JobOut, MeasurementIn, MeasurementOut, ShareLinkIn, ShareLinkOut
from ..schemas.layout import Layout
from ..security import (
    Principal, get_principal, get_user, new_share_token, require, share_limiter, verify_file_signature,
)
from ..storage import check_key, get_storage
from .deps import option_or_404, space_or_404, twin_or_404, unprocessable

router = APIRouter()


# ------------------------------------------------------------------------------------------- measurements
def measure_value(body: MeasurementIn, layout: Layout | None) -> float:
    pts = body.points
    if body.kind == "distance":
        if len(pts) < 2:
            raise unprocessable("a distance needs at least two points")
        return sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
    if body.kind == "height":
        if len(pts) != 2:
            raise unprocessable("a height needs two points")
        return abs(pts[1][2] - pts[0][2])
    if body.kind == "area":
        if len(pts) < 3:
            raise unprocessable("an area needs at least three points")
        return float(as_polygonal(Polygon([(x, y) for x, y, _ in pts])).area)
    # clearance
    if body.object_ids and len(body.object_ids) == 2 and layout is not None:
        objs = layout.object_map()
        try:
            a, b = objs[body.object_ids[0]], objs[body.object_ids[1]]
        except KeyError:
            raise unprocessable("clearance objects not found in the layout") from None
        return float(object_footprint(a).distance(object_footprint(b)))
    if len(pts) != 2:
        raise unprocessable("a clearance needs two points or two object ids")
    return math.dist(pts[0][:2], pts[1][:2])


@router.get("/twins/{twin_id}/measurements", response_model=list[MeasurementOut], tags=["measurements"])
def list_measurements(twin_id: str, option_id: str | None = None, p: Principal = Depends(get_principal),
                      db: Session = Depends(get_db)):
    twin_or_404(db, p, twin_id)
    q = select(Measurement).where(Measurement.twin_id == twin_id)
    if option_id:
        q = q.where((Measurement.option_id == option_id) | Measurement.option_id.is_(None))
    return list(db.scalars(q.order_by(Measurement.created_at)))


@router.post("/twins/{twin_id}/measurements", response_model=MeasurementOut, status_code=201, tags=["measurements"])
def add_measurement(twin_id: str, body: MeasurementIn, p: Principal = Depends(get_user),
                    db: Session = Depends(get_db)) -> Measurement:
    twin = twin_or_404(db, p, twin_id)
    layout = None
    if body.option_id:
        opt = option_or_404(db, p, body.option_id)
        if opt.twin_id != twin.id:
            raise unprocessable("option belongs to another twin")
        layout = Layout.model_validate(opt.layout)
    elif twin.layout:
        layout = Layout.model_validate(twin.layout)
    m = Measurement(twin_id=twin.id, option_id=body.option_id, kind=body.kind, points=[list(pt) for pt in body.points],
                    value=round(measure_value(body, layout), 4), label=body.label, created_by=p.user.id)
    db.add(m)
    db.commit()
    return m


@router.delete("/measurements/{measurement_id}", status_code=204, tags=["measurements"])
def delete_measurement(measurement_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> None:
    m = db.get(Measurement, measurement_id)
    if m is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "measurement not found")
    twin_or_404(db, p, m.twin_id)
    db.delete(m)
    db.commit()


# ------------------------------------------------------------------------------------------- share links
def _share_out(link: ShareLink, token: str | None = None) -> ShareLinkOut:
    out = ShareLinkOut.model_validate(link)
    if token:
        out.url = f"{get_settings().frontend_base_url.rstrip('/')}/shared/{token}"
    return out


@router.post("/share-links", response_model=ShareLinkOut, status_code=201, tags=["share"])
def create_share(body: ShareLinkIn, request: Request, p: Principal = Depends(require("share:create")),
                 db: Session = Depends(get_db)) -> ShareLinkOut:
    space = space_or_404(db, p, body.space_id)
    if body.twin_id:
        twin = twin_or_404(db, p, body.twin_id)
        if twin.space_id != space.id:
            raise unprocessable("twin belongs to another space")
    for oid in body.option_ids:
        opt = option_or_404(db, p, oid)
        if opt.space_id != space.id:
            raise unprocessable("option belongs to another space")
    token, token_hash = new_share_token()
    link = ShareLink(org_id=p.org_id, space_id=space.id, twin_id=body.twin_id, option_ids=body.option_ids,
                     token_hash=token_hash, token_hint=token[:6], permission=body.permission, label=body.label,
                     expires_at=datetime.now(timezone.utc) + timedelta(hours=body.expires_in_hours),
                     created_by=p.user.id if p.user else None)
    db.add(link)
    db.commit()
    audit(db, "share.create", principal=p, request=request, target_type="share_link", target_id=link.id,
          space_id=space.id, details={"options": body.option_ids, "hours": body.expires_in_hours,
                                      "permission": body.permission})
    return _share_out(link, token)


@router.get("/share-links", response_model=list[ShareLinkOut], tags=["share"])
def list_shares(space_id: str, p: Principal = Depends(require("share:create")), db: Session = Depends(get_db)):
    space_or_404(db, p, space_id)
    return [_share_out(s) for s in db.scalars(select(ShareLink).where(ShareLink.space_id == space_id)
                                               .order_by(ShareLink.created_at.desc()))]


@router.delete("/share-links/{link_id}", status_code=204, tags=["share"])
def revoke_share(link_id: str, request: Request, p: Principal = Depends(require("share:create")),
                 db: Session = Depends(get_db)) -> None:
    link = db.get(ShareLink, link_id)
    if link is None or link.org_id != p.org_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "share link not found")
    link.revoked_at = datetime.now(timezone.utc)
    db.commit()
    audit(db, "share.revoke", principal=p, request=request, target_type="share_link", target_id=link.id,
          space_id=link.space_id)


@router.get("/shared/resolve", tags=["share"])
def resolve_share(request: Request, p: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> dict:
    """Entry point of a client's view-only link: what the link may show."""
    if p.share is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "pass the share token in X-Share-Token")
    ip = request.client.host if request.client else "?"
    if not share_limiter.hit(ip):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many requests")
    link = db.get(ShareLink, p.share.id)
    link.access_count += 1
    link.last_access_at = datetime.now(timezone.utc)
    db.commit()
    audit(db, "share.access", principal=p, request=request, target_type="share_link", target_id=link.id,
          space_id=link.space_id)
    space = db.get(Space, link.space_id)
    twin = db.get(Twin, link.twin_id) if link.twin_id else db.scalar(
        select(Twin).where(Twin.space_id == space.id, Twin.status == "published").order_by(Twin.version.desc()))
    return {"space": {"id": space.id, "name": space.name, "type": space.type},
            "twin_id": twin.id if twin else None, "option_ids": link.option_ids, "permission": link.permission,
            "expires_at": link.expires_at.isoformat(), "label": link.label}


# ------------------------------------------------------------------------------------------- exports
EXPORT_TYPES = {"glb": "model/gltf-binary", "dxf": "image/vnd.dxf", "pdf": "application/pdf"}


def _render_export(fmt: str, layout: Layout, title: str, subtitle: str | None, metrics: dict | None) -> bytes:
    if fmt == "glb":
        from ..exporters.gltf import export_glb

        return export_glb(layout, title=title)
    if fmt == "dxf":
        from ..exporters.dxf import export_dxf

        return export_dxf(layout)
    from ..exporters.pdf_plan import export_plan_pdf

    return export_plan_pdf(layout, title=title, subtitle=subtitle, metrics=metrics)


def _safe_name(s: str) -> str:
    """ASCII file-name stem (non-ASCII letters are transliterated: café → cafe)."""
    import unicodedata

    ascii_ = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return "".join(c if c.isalnum() or c in "-_" else "-" for c in ascii_).strip("-")[:60] or "export"


def attachment(filename: str, original: str | None = None) -> dict[str, str]:
    """Content-Disposition with an ASCII name and the UTF-8 original (RFC 6266 / 5987)."""
    from urllib.parse import quote

    value = f'attachment; filename="{filename}"'
    if original and original != filename:
        value += f"; filename*=UTF-8''{quote(original)}"
    return {"Content-Disposition": value}


@router.get("/options/{option_id}/export/{fmt}", tags=["export"])
def export_option(option_id: str, fmt: str, request: Request, p: Principal = Depends(require("export")),
                  db: Session = Depends(get_db)) -> Response:
    """glTF (3D), DXF (plan) and a dimensioned PDF plan (DT-FR-70)."""
    if fmt not in EXPORT_TYPES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "format must be glb, dxf or pdf")
    opt = option_or_404(db, p, option_id)
    space = db.get(Space, opt.space_id)
    metrics = None
    if fmt == "pdf":
        from ..services.options import evaluation

        metrics = evaluation(db, opt)["metrics"]
    data = _render_export(fmt, Layout.model_validate(opt.layout), space.name, f"Option: {opt.name} (v{opt.version})",
                          metrics)
    audit(db, f"export.{fmt}", principal=p, request=request, target_type="option", target_id=opt.id,
          space_id=opt.space_id, details={"version": opt.version, "bytes": len(data)})
    fname = f"{_safe_name(space.name)}-{_safe_name(opt.name)}-v{opt.version}.{fmt}"
    return Response(data, media_type=EXPORT_TYPES[fmt],
                    headers=attachment(fname, f"{space.name}-{opt.name}-v{opt.version}.{fmt}"))


@router.get("/twins/{twin_id}/export/{fmt}", tags=["export"])
def export_twin(twin_id: str, fmt: str, request: Request, p: Principal = Depends(require("export")),
                db: Session = Depends(get_db)) -> Response:
    if fmt not in EXPORT_TYPES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "format must be glb, dxf or pdf")
    twin = twin_or_404(db, p, twin_id)
    space = db.get(Space, twin.space_id)
    data = _render_export(fmt, Layout.model_validate(twin.layout or {}), space.name, f"As-built twin v{twin.version}",
                          None)
    audit(db, f"export.{fmt}", principal=p, request=request, target_type="twin", target_id=twin.id,
          space_id=twin.space_id, details={"bytes": len(data)})
    fname = f"{_safe_name(space.name)}-asbuilt-v{twin.version}.{fmt}"
    return Response(data, media_type=EXPORT_TYPES[fmt],
                    headers=attachment(fname, f"{space.name}-asbuilt-v{twin.version}.{fmt}"))


@router.post("/twins/{twin_id}/send-to-decor", tags=["export"])
def send_to_decor(twin_id: str, body: dict, request: Request, p: Principal = Depends(require("export")),
                  db: Session = Depends(get_db)) -> dict:
    """Hand a venue twin to PRD 5 (Decor Visualizer) for styling (DT-FR-72)."""
    from ..services.integrations import send_to_decor as _send

    twin = twin_or_404(db, p, twin_id)
    option = option_or_404(db, p, body["option_id"]) if body.get("option_id") else None
    result = _send(db, twin, option)
    audit(db, "export.decor_handoff", principal=p, request=request, target_type="twin", target_id=twin.id,
          space_id=twin.space_id, details={"option_id": option.id if option else None, "status": result.get("status")})
    return result


# ------------------------------------------------------------------------------------------- files
@router.get("/files/{key:path}", tags=["files"])
def get_file(key: str, exp: int, sig: str) -> FileResponse:
    """Signed, expiring file URLs so the browser's splat/point-cloud loaders can fetch assets without headers."""
    try:
        check_key(key)
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "bad key") from None
    if not verify_file_signature(key, exp, sig):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "link expired or invalid")
    try:
        path = get_storage().local_path(key)
    except FileNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found") from None
    return FileResponse(path, headers={"Cache-Control": "private, max-age=3600"})


# ------------------------------------------------------------------------------------------- jobs, admin
@router.get("/jobs/{job_id}", response_model=JobOut, tags=["jobs"])
def get_job(job_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> Job:
    job = db.get(Job, job_id)
    if job is None or (job.org_id and job.org_id != p.org_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found")
    return job


@router.post("/jobs/{job_id}/cancel", response_model=JobOut, tags=["jobs"])
def cancel(job_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> Job:
    job = db.get(Job, job_id)
    if job is None or (job.org_id and job.org_id != p.org_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found")
    return cancel_job(db, job_id)


@router.get("/jobs", response_model=list[JobOut], tags=["jobs"])
def list_jobs(space_id: str | None = None, status_: str | None = None, limit: int = 50,
              p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> list[Job]:
    q = select(Job).where(Job.org_id == p.org_id)
    if space_id:
        q = q.where(Job.space_id == space_id)
    if status_:
        q = q.where(Job.status == status_)
    return list(db.scalars(q.order_by(Job.created_at.desc()).limit(min(limit, 500))))


@router.get("/audit", tags=["admin"])
def audit_log(space_id: str | None = None, action: str | None = None, limit: int = 200,
              p: Principal = Depends(require("audit:view")), db: Session = Depends(get_db)) -> list[dict]:
    q = select(AuditLog).where(AuditLog.org_id == p.org_id)
    if space_id:
        q = q.where(AuditLog.space_id == space_id)
    if action:
        q = q.where(AuditLog.action.like(f"{action}%"))
    rows = db.scalars(q.order_by(AuditLog.created_at.desc()).limit(min(limit, 2000)))
    return [{"id": r.id, "at": r.created_at.isoformat(), "actor": r.actor, "action": r.action,
             "target_type": r.target_type, "target_id": r.target_id, "space_id": r.space_id, "details": r.details,
             "ip": r.ip} for r in rows]


@router.get("/training-samples", tags=["admin"])
def training_samples(limit: int = 1000, p: Principal = Depends(require("audit:view")),
                     db: Session = Depends(get_db)) -> dict:
    """Reviewer corrections exported as a dataset for retraining the detectors (DT-FR-15)."""
    rows = list(db.scalars(select(TrainingSample).where(TrainingSample.org_id == p.org_id)
                           .order_by(TrainingSample.created_at.desc()).limit(min(limit, 20000))))
    return {"count": len(rows), "samples": [
        {"id": r.id, "kind": r.kind, "twin_id": r.twin_id, "object_id": r.twin_object_id, "before": r.before,
         "after": r.after, "crops": r.crops, "created_at": r.created_at.isoformat()} for r in rows]}


@router.get("/health", tags=["admin"])
def health() -> dict:
    return {"status": "ok", "time": datetime.now(timezone.utc).isoformat()}


@router.get("/ready", tags=["admin"])
def ready(db: Session = Depends(get_db)) -> dict:
    db.execute(text("SELECT 1"))
    from ..pipeline.capabilities import capabilities

    return {"status": "ready", "database": "ok", "pipeline": capabilities(), "region": get_settings().hosting_region}


@router.get("/ai/status", tags=["ai"])
def ai_status(p: Principal = Depends(get_user)) -> dict:
    from ..ai.gemini import gemini_status

    return gemini_status()


@router.get("/users/{user_id}/name", tags=["auth"])
def user_name(user_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> dict:
    u = db.get(User, user_id)
    if u is None or u.org_id != p.org_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "user not found")
    return {"id": u.id, "name": u.name}

