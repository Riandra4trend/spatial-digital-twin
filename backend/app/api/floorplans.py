from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import audit
from ..db import get_db
from ..jobs.queue import enqueue
from ..models import FloorPlanImport, Space
from ..schemas.api import OptionDetail
from ..schemas.layout import Layout, empty_layout
from ..security import Principal, get_user, require
from ..services.floorplans import MAX_BYTES, apply_import, create_import
from ..services.options import save_layout
from ..services.twins import create_manual_twin
from ..storage import file_url
from .deps import option_or_404, space_or_404, unprocessable
from .twins import twin_out

router = APIRouter(tags=["floorplans"])


def _out(fp: FloorPlanImport) -> dict:
    return {"id": fp.id, "space_id": fp.space_id, "kind": fp.kind, "status": fp.status, "error": fp.error,
            "result": fp.result, "image_url": file_url(fp.image_key) if fp.image_key else None,
            "created_at": fp.created_at.isoformat()}


@router.post("/spaces/{space_id}/floorplans", status_code=202)
async def upload_floorplan(space_id: str, request: Request, file: UploadFile = File(...),
                           p: Principal = Depends(require("option:edit")), db: Session = Depends(get_db)) -> dict:
    space = space_or_404(db, p, space_id)
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "floor-plan files are limited to 50 MB")
    try:
        fp = create_import(db, space, file.filename or "plan", data, p.user.id)
    except ValueError as e:
        raise unprocessable(str(e)) from None
    job = enqueue(db, "floorplan.parse", {"import_id": fp.id}, org_id=p.org_id, space_id=space.id)
    audit(db, "floorplan.upload", principal=p, request=request, target_type="floorplan", target_id=fp.id,
          space_id=space.id, details={"kind": fp.kind, "bytes": len(data)})
    return {"import": _out(fp), "job_id": job.id}


@router.get("/spaces/{space_id}/floorplans")
def list_floorplans(space_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> list[dict]:
    space_or_404(db, p, space_id)
    return [_out(fp) for fp in db.scalars(select(FloorPlanImport).where(FloorPlanImport.space_id == space_id)
                                          .order_by(FloorPlanImport.created_at.desc()))]


@router.get("/floorplans/{import_id}")
def get_floorplan(import_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> dict:
    fp = db.get(FloorPlanImport, import_id)
    if fp is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "floor-plan import not found")
    space_or_404(db, p, fp.space_id)
    return _out(fp)


@router.post("/floorplans/{import_id}/apply")
def apply(import_id: str, body: dict, request: Request, p: Principal = Depends(require("option:edit")),
          db: Session = Depends(get_db)) -> dict:
    """Scale (reference line), align (point pairs) and merge the proposal into an option or a new twin.

    ``target``: ``preview`` (default, nothing saved) | ``option`` (needs option_id + base_version) | ``new_twin``.
    """
    fp = db.get(FloorPlanImport, import_id)
    if fp is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "floor-plan import not found")
    space: Space = space_or_404(db, p, fp.space_id)
    if fp.status != "ready":
        raise HTTPException(status.HTTP_409_CONFLICT, f"the import is {fp.status}")
    target = body.get("target", "preview")
    if target == "option":
        opt = option_or_404(db, p, str(body.get("option_id")))
        base = Layout.model_validate(opt.layout)
    else:
        opt = None
        base = empty_layout(space.type)
    try:
        new_layout = apply_import(base, fp, body)
    except (ValueError, KeyError, TypeError) as e:
        raise unprocessable(f"could not apply the floor plan: {e}") from None
    if target == "preview":
        return {"layout": new_layout.model_dump(mode="json")}
    if target == "option":
        save_layout(db, opt, new_layout, int(body.get("base_version", opt.version)), p.user.id,
                    f"floor plan import ({fp.kind})")
        db.commit()
        audit(db, "floorplan.apply", principal=p, request=request, target_type="option", target_id=opt.id,
              space_id=space.id)
        return {"option": OptionDetail.model_validate(opt).model_dump(mode="json")}
    if target == "new_twin":
        twin, baseline = create_manual_twin(db, space, new_layout, p.user.id, source="floorplan")
        audit(db, "floorplan.apply", principal=p, request=request, target_type="twin", target_id=twin.id,
              space_id=space.id)
        return {"twin": twin_out(twin).model_dump(mode="json"), "baseline_option_id": baseline.id}
    raise unprocessable("target must be preview, option or new_twin")

