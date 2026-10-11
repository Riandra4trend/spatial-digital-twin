from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit import audit
from ..db import get_db
from ..library.catalog import items_for
from ..models import Asset, Camera, Option, Scan, Scenario, Space, Twin
from ..schemas.api import SpaceIn, SpaceOut, SpaceUpdate
from ..security import Principal, get_principal, get_user, require
from ..services.purge import purge_space_data
from .deps import space_or_404

router = APIRouter(tags=["spaces"])


@router.get("/spaces", response_model=list[SpaceOut])
def list_spaces(p: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> list[Space]:
    q = select(Space).where(Space.org_id == p.org_id, Space.deleted_at.is_(None)).order_by(Space.updated_at.desc())
    if p.share is not None:
        q = q.where(Space.id == p.share.space_id)
    if p.api_key is not None and p.api_key.space_id:
        q = q.where(Space.id == p.api_key.space_id)
    return list(db.scalars(q))


@router.post("/spaces", response_model=SpaceOut, status_code=201)
def create_space(body: SpaceIn, request: Request, p: Principal = Depends(require("space:create")),
                 db: Session = Depends(get_db)) -> Space:
    space = Space(org_id=p.org_id, created_by=p.id if p.user else None, **body.model_dump())
    db.add(space)
    db.commit()
    audit(db, "space.create", principal=p, request=request, target_type="space", target_id=space.id,
          space_id=space.id)
    return space


@router.get("/spaces/{space_id}", response_model=SpaceOut)
def get_space(space_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> Space:
    return space_or_404(db, p, space_id)


@router.patch("/spaces/{space_id}", response_model=SpaceOut)
def update_space(space_id: str, body: SpaceUpdate, request: Request, p: Principal = Depends(require("space:edit")),
                 db: Session = Depends(get_db)) -> Space:
    space = space_or_404(db, p, space_id)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(space, k, v)
    db.commit()
    audit(db, "space.update", principal=p, request=request, target_type="space", target_id=space.id,
          space_id=space.id, details=body.model_dump(exclude_unset=True))
    return space


@router.delete("/spaces/{space_id}", status_code=204)
def delete_space(space_id: str, request: Request, purge: bool = True, p: Principal = Depends(require("space:delete")),
                 db: Session = Depends(get_db)) -> None:
    """Delete a space. Scans are the client's data: with ``purge`` all stored files are removed too."""
    space = space_or_404(db, p, space_id)
    space.deleted_at = datetime.now(timezone.utc)
    db.commit()
    removed = purge_space_data(db, space) if purge else 0
    audit(db, "space.delete", principal=p, request=request, target_type="space", target_id=space.id,
          space_id=space.id, details={"purged_files": removed})


@router.get("/spaces/{space_id}/summary")
def space_summary(space_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> dict:
    space = space_or_404(db, p, space_id)
    twins = list(db.scalars(select(Twin).where(Twin.space_id == space.id).order_by(Twin.version.desc())))
    latest = twins[0] if twins else None
    n = lambda model, *conds: db.scalar(select(func.count()).select_from(model).where(*conds)) or 0  # noqa: E731
    return {
        "space": SpaceOut.model_validate(space).model_dump(mode="json"),
        "latest_twin": {"id": latest.id, "version": latest.version, "status": latest.status,
                        "source": latest.source} if latest else None,
        "twins": len(twins),
        "scans": n(Scan, Scan.space_id == space.id),
        "scans_in_progress": n(Scan, Scan.space_id == space.id, Scan.status.in_(["queued", "processing"])),
        "options": n(Option, Option.space_id == space.id, Option.is_temporary.is_(False)),
        "scenarios": n(Scenario, Scenario.space_id == space.id),
        "cameras": n(Camera, Camera.space_id == space.id),
    }


@router.get("/library")
def library(space_type: str | None = None, category: str | None = None, p: Principal = Depends(get_principal),
            db: Session = Depends(get_db)) -> dict:
    items = [it.model_dump() for it in items_for(space_type, category)]
    custom = db.scalars(select(Asset).where(Asset.org_id == p.org_id)).all()
    for a in custom:
        if space_type and a.space_types and space_type not in a.space_types:
            continue
        items.append({"id": f"custom.{a.id}", "name": a.name, "category": a.category, "space_types": a.space_types,
                      "size": a.size, "shape": a.shape, "seats": a.seats, "model": "box", "color": a.color,
                      "resizable": True, "tags": ["custom"], "attributes": {"asset_id": a.id}})
    return {"items": items}


@router.post("/library/custom", status_code=201)
def create_custom_item(body: dict, p: Principal = Depends(require("option:edit")), db: Session = Depends(get_db)) -> dict:
    """Custom objects by dimensions (DT-FR-33)."""
    from ..schemas.layout import SPACE_TYPES

    name = str(body.get("name", "")).strip()[:200]
    size = body.get("size")
    if not name or not isinstance(size, list) or len(size) != 3 or any(
            not isinstance(v, (int, float)) or not 0 < v <= 100 for v in size):
        from .deps import unprocessable

        raise unprocessable("name and size [w, d, h] in metres (0–100) are required")
    space_types = [t for t in body.get("space_types", []) if t in SPACE_TYPES]
    asset = Asset(org_id=p.org_id, name=name, category=str(body.get("category", "other"))[:64],
                  space_types=space_types, size=[float(v) for v in size],
                  shape="round" if body.get("shape") == "round" else "box", seats=max(0, int(body.get("seats", 0))),
                  color=str(body.get("color", "#b0bec5"))[:16], created_by=p.id)
    db.add(asset)
    db.commit()
    return {"id": f"custom.{asset.id}", "name": asset.name}
