"""PRD 1 (live CCTV analytics) zone sync and the PRD 5 (Decor Visualizer) hand-off."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..live.homography import apply_h
from ..models import Camera, Option, Space, Twin
from ..schemas.layout import Layout, Zone, new_id
from ..storage import file_url
from .options import save_layout

log = logging.getLogger("sdt.integrations")


def _baseline(db: Session, space_id: str) -> Option | None:
    twin = db.scalar(select(Twin).where(Twin.space_id == space_id, Twin.status == "published")
                     .order_by(Twin.version.desc()))
    if twin is None:
        return None
    return db.scalar(select(Option).where(Option.twin_id == twin.id, Option.is_baseline.is_(True)))


def _parse_ts(v: Any) -> datetime | None:
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def merge_prd1_zones(db: Session, space: Space, zones: list[dict[str, Any]], cams: dict[str, Camera]) -> dict[str, Any]:
    opt = _baseline(db, space.id)
    if opt is None:
        return {"updated": 0, "created": 0, "skipped": len(zones), "reason": "no published twin"}
    layout = Layout.model_validate(opt.layout)
    current = {z.prd1_zone_id: z for z in layout.zones if z.prd1_zone_id}
    by_local = {z.id: z for z in layout.zones}
    out = list(layout.zones)
    created = updated = skipped = 0
    errors: list[str] = []
    for raw in zones[:500]:
        ext = str(raw.get("id") or "")
        if not ext:
            skipped += 1
            continue
        poly = raw.get("floor_polygon")
        if not poly and raw.get("camera_id") and raw.get("image_polygon"):
            cam = cams.get(str(raw["camera_id"]))
            H = (cam.calibration or {}).get("homography") if cam else None
            if H is None:
                errors.append(f"zone {ext}: camera {raw['camera_id']} is not calibrated")
                skipped += 1
                continue
            poly = apply_h(H, raw["image_polygon"]).round(3).tolist()
        if not poly or len(poly) < 3:
            skipped += 1
            continue
        incoming_ts = _parse_ts(raw.get("updated_at")) or datetime.now(timezone.utc)
        existing = current.get(ext) or by_local.get(str(raw.get("local_id", "")))
        kind = raw.get("kind") if raw.get("kind") in Zone.model_fields["kind"].annotation.__args__ else "other"  # type: ignore[union-attr]
        if existing is not None:
            ours = _parse_ts(existing.updated_at)
            if ours is not None and ours >= incoming_ts:
                skipped += 1
                continue
            idx = out.index(existing)
            out[idx] = existing.model_copy(update={"polygon": [tuple(p) for p in poly], "name": raw.get("name", existing.name),
                                                   "kind": kind, "prd1_zone_id": ext,
                                                   "updated_at": incoming_ts.isoformat()})
            updated += 1
        else:
            out.append(Zone(id=new_id("zone"), name=str(raw.get("name", "PRD 1 zone"))[:100], kind=kind,
                            polygon=[tuple(p) for p in poly], prd1_zone_id=ext, updated_at=incoming_ts.isoformat()))
            created += 1
    if created or updated:
        save_layout(db, opt, layout.model_copy(update={"zones": out}), opt.version, None, "PRD 1 zone sync", force=True)
        db.commit()
    return {"updated": updated, "created": created, "skipped": skipped, "errors": errors}


def push_zones_to_prd1(db: Session, space: Space, zones_payload: dict[str, Any]) -> dict[str, Any]:
    s = get_settings()
    if not s.prd1_api_url:
        return {"status": "not_configured"}
    try:
        r = httpx.post(f"{s.prd1_api_url.rstrip('/')}/zones", json=zones_payload, timeout=10,
                       headers={"Authorization": f"Bearer {s.prd1_api_key}"} if s.prd1_api_key else {})
        return {"status": "sent" if r.is_success else "rejected", "http_status": r.status_code}
    except httpx.HTTPError as e:
        log.warning("PRD 1 zone push failed: %s", e)
        return {"status": "failed", "error": str(e)}


def send_to_decor(db: Session, twin: Twin, option: Option | None) -> dict[str, Any]:
    """Package the venue (layout, links to 3D assets) for PRD 5 and post it when the endpoint is configured."""
    s = get_settings()
    space = db.get(Space, twin.space_id)
    layout = option.layout if option else twin.layout
    assets = {k: file_url(v, ttl_s=7 * 24 * 3600) for k, v in (twin.assets or {}).items()
              if isinstance(v, str) and k in ("splat_web", "splat", "mesh", "points")}
    package = {
        "source": "spatial-digital-twin", "version": 1, "space": {"id": space.id, "name": space.name, "type": space.type},
        "twin": {"id": twin.id, "version": twin.version, "scale_source": twin.scale_source},
        "option": {"id": option.id, "name": option.name, "version": option.version} if option else None,
        "layout": layout, "assets": assets,
        "exports": {fmt: f"{s.public_base_url.rstrip('/')}/api/v1/{'options/' + option.id if option else 'twins/' + twin.id}/export/{fmt}"
                    for fmt in ("glb", "dxf", "pdf")},
    }
    if not s.decor_api_url:
        return {"status": "packaged", "package": package,
                "message": "SDT_DECOR_API_URL is not set; download this package and import it in the Decor Visualizer"}
    try:
        r = httpx.post(f"{s.decor_api_url.rstrip('/')}/venues", json=package, timeout=20,
                       headers={"Authorization": f"Bearer {s.decor_api_key}"} if s.decor_api_key else {})
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        return {"status": "sent" if r.is_success else "rejected", "http_status": r.status_code, "response": body}
    except httpx.HTTPError as e:
        return {"status": "failed", "error": str(e), "package": package}
