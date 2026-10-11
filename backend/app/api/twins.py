from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import audit
from ..db import get_db
from ..demo_layouts import DEMO_LAYOUTS
from ..jobs.queue import enqueue
from ..library.catalog import get_item
from ..models import Scan, Twin, TwinObject
from ..schemas.api import (
    ArchitectureUpdate, ScaleCorrectionIn, TwinCreateIn, TwinObjectCreate, TwinObjectOut, TwinObjectUpdate, TwinOut,
)
from ..schemas.layout import Layout, new_id
from ..security import Principal, get_principal, require
from ..services.dimensions import VERIFY_BELOW
from ..services.twins import (
    apply_scale_correction, create_manual_twin, publish_twin, record_training, refresh_report,
)
from ..storage import file_url, get_storage
from .deps import space_or_404, twin_or_404, unprocessable

router = APIRouter(tags=["twins"])

ASSET_KEYS = ("points", "mesh", "splat", "splat_web", "splat_noceiling", "thumbnail", "floor_texture")


def twin_out(twin: Twin) -> TwinOut:
    out = TwinOut.model_validate(twin)
    store = get_storage()
    urls = {}
    for k in ASSET_KEYS:
        key = (twin.assets or {}).get(k)
        if isinstance(key, str) and store.exists(key):
            urls[k] = file_url(key)
    out.asset_urls = urls
    return out


def twin_object_out(o: TwinObject) -> TwinObjectOut:
    out = TwinObjectOut.model_validate(o)
    store = get_storage()
    out.crop_urls = [file_url(k) for k in o.crops if store.exists(k)]
    out.verify = min(o.confidence, o.size_confidence or o.confidence) < VERIFY_BELOW
    return out


@router.get("/spaces/{space_id}/twins", response_model=list[TwinOut])
def list_twins(space_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> list[TwinOut]:
    space_or_404(db, p, space_id)
    q = select(Twin).where(Twin.space_id == space_id).order_by(Twin.version.desc())
    if p.share is not None:
        q = q.where(Twin.status == "published")
    return [twin_out(t) for t in db.scalars(q)]


@router.post("/spaces/{space_id}/twins", response_model=TwinOut, status_code=201)
def create_twin(space_id: str, body: TwinCreateIn, request: Request, p: Principal = Depends(require("option:edit")),
                db: Session = Depends(get_db)) -> TwinOut:
    """Phase 1: a twin from manual drawing / floor-plan import (no scan needed)."""
    space = space_or_404(db, p, space_id)
    layout = body.layout
    if body.from_demo:
        fn = DEMO_LAYOUTS.get(body.from_demo)
        if fn is None:
            raise unprocessable(f"unknown demo '{body.from_demo}'", available=list(DEMO_LAYOUTS))
        layout = fn()
    twin, _ = create_manual_twin(db, space, layout, p.id if p.user else None)
    audit(db, "twin.create", principal=p, request=request, target_type="twin", target_id=twin.id, space_id=space.id)
    return twin_out(twin)


@router.get("/twins/{twin_id}", response_model=TwinOut)
def get_twin(twin_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> TwinOut:
    twin = twin_or_404(db, p, twin_id)
    if p.share is not None and twin.status != "published":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "twin not found")
    return twin_out(twin)


@router.get("/twins/{twin_id}/scans")
def twin_scans(twin_id: str, p: Principal = Depends(require("scan:review")), db: Session = Depends(get_db)) -> list[dict]:
    twin_or_404(db, p, twin_id)
    return [{"id": s.id, "status": s.status, "kind": s.kind, "level_id": s.level_id, "transform": s.transform,
             "created_at": s.created_at.isoformat()} for s in db.scalars(select(Scan).where(Scan.twin_id == twin_id))]


# ------------------------------------------------------------------------------------------- review step
@router.get("/twins/{twin_id}/objects", response_model=list[TwinObjectOut])
def list_objects(twin_id: str, p: Principal = Depends(require("scan:review")), db: Session = Depends(get_db)):
    twin_or_404(db, p, twin_id)
    objs = db.scalars(select(TwinObject).where(TwinObject.twin_id == twin_id).order_by(TwinObject.confidence))
    return [twin_object_out(o) for o in objs]


def _editable(twin: Twin) -> None:
    if twin.status not in ("review", "draft"):
        raise HTTPException(status.HTTP_409_CONFLICT, f"the twin is {twin.status}; detected items can only be edited "
                                                      "during review (edit published layouts through options)")


@router.patch("/twins/{twin_id}/objects/{object_id}", response_model=TwinObjectOut)
def update_object(twin_id: str, object_id: str, body: TwinObjectUpdate, p: Principal = Depends(require("scan:review")),
                  db: Session = Depends(get_db)) -> TwinObjectOut:
    twin = twin_or_404(db, p, twin_id)
    _editable(twin)
    o = db.get(TwinObject, object_id)
    if o is None or o.twin_id != twin.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "object not found")
    before = {"category": o.category, "library_id": o.library_id, "size": list(o.size), "pose": dict(o.pose),
              "status": o.status}
    if "library_id" in body.model_fields_set:  # an explicit null means "keep as a scanned block"
        if body.library_id is not None:
            item = get_item(body.library_id)
            if item is None and not body.library_id.startswith("custom."):
                raise unprocessable(f"unknown library item {body.library_id}")
            if item and body.category is None:
                o.category = item.category
        o.library_id = body.library_id
    if body.category is not None:
        o.category = body.category
    if body.label is not None:
        o.label = body.label
    if body.size is not None:
        o.size = [float(v) for v in body.size]
    if body.shape is not None:
        o.shape = body.shape
    if body.pose is not None:
        o.pose = {**o.pose, **{k: float(v) for k, v in body.pose.items() if k in ("x", "y", "z", "rotation")}}
    changed_kinds = []
    if (body.category is not None and body.category != before["category"]) or (
            "library_id" in body.model_fields_set and body.library_id != before["library_id"]):
        changed_kinds.append("class")
    if body.size is not None and any(abs(a - b) > 0.005 for a, b in zip(body.size, before["size"])):
        changed_kinds.append("size")
    if body.pose is not None:
        changed_kinds.append("pose")
    if body.status == "rejected" and before["status"] != "rejected":
        changed_kinds.append("rejection")
    if body.status is not None:
        o.status = body.status
    elif changed_kinds:
        o.status = "confirmed"  # a corrected item counts as reviewed
    o.reviewed_by = p.id if p.user else None
    o.reviewed_at = datetime.now(timezone.utc)
    after = {"category": o.category, "library_id": o.library_id, "size": list(o.size), "pose": dict(o.pose),
             "status": o.status}
    for kind in changed_kinds:
        record_training(db, p.org_id, twin, o, kind, before, after, p.id if p.user else None)
    if changed_kinds:
        o.detection = {**(o.detection or {}), "corrected": True}
    refresh_report(db, twin)
    db.commit()
    return twin_object_out(o)


@router.post("/twins/{twin_id}/objects", response_model=TwinObjectOut, status_code=201)
def add_object(twin_id: str, body: TwinObjectCreate, p: Principal = Depends(require("scan:review")),
               db: Session = Depends(get_db)) -> TwinObjectOut:
    """A reviewer adds an item the detector missed (becomes training data)."""
    twin = twin_or_404(db, p, twin_id)
    _editable(twin)
    o = TwinObject(twin_id=twin.id, object_key=new_id("obj"), category=body.category, library_id=body.library_id,
                   label=body.label, pose={k: float(v) for k, v in body.pose.items()}, size=list(body.size),
                   shape=body.shape, confidence=1.0, size_confidence=1.0, source="drawn", status="confirmed",
                   reviewed_by=p.id if p.user else None, reviewed_at=datetime.now(timezone.utc))
    db.add(o)
    db.flush()
    record_training(db, p.org_id, twin, o, "addition", {}, {"category": o.category, "size": o.size, "pose": o.pose},
                    p.id if p.user else None)
    refresh_report(db, twin)
    db.commit()
    return twin_object_out(o)


@router.post("/twins/{twin_id}/objects/confirm")
def confirm_objects(twin_id: str, min_confidence: float = 0.0, p: Principal = Depends(require("scan:review")),
                    db: Session = Depends(get_db)) -> dict:
    twin = twin_or_404(db, p, twin_id)
    _editable(twin)
    n = 0
    now = datetime.now(timezone.utc)
    for o in db.scalars(select(TwinObject).where(TwinObject.twin_id == twin.id, TwinObject.status == "pending")):
        if o.confidence >= min_confidence:
            o.status, o.reviewed_by, o.reviewed_at = "confirmed", (p.id if p.user else None), now
            n += 1
    db.commit()
    return {"confirmed": n}


@router.put("/twins/{twin_id}/architecture", response_model=TwinOut)
def update_architecture(twin_id: str, body: ArchitectureUpdate, p: Principal = Depends(require("scan:review")),
                        db: Session = Depends(get_db)) -> TwinOut:
    """Correct detected walls, doors, room outline and heights during review."""
    twin = twin_or_404(db, p, twin_id)
    _editable(twin)
    before = Layout.model_validate(twin.layout or {})
    new = body.layout.model_copy(update={"objects": []})
    if [w.model_dump() for w in before.walls] != [w.model_dump() for w in new.walls] or \
            [r.model_dump() for r in before.rooms] != [r.model_dump() for r in new.rooms]:
        record_training(db, p.org_id, twin, None, "dimension",
                        {"walls": len(before.walls), "rooms": [r.model_dump(mode="json") for r in before.rooms]},
                        {"walls": len(new.walls), "rooms": [r.model_dump(mode="json") for r in new.rooms]},
                        p.id if p.user else None)
    twin.layout = new.model_dump(mode="json")
    refresh_report(db, twin)
    db.commit()
    return twin_out(twin)


@router.post("/twins/{twin_id}/scale", response_model=TwinOut)
def scale_twin(twin_id: str, body: ScaleCorrectionIn, request: Request, p: Principal = Depends(require("scan:review")),
               db: Session = Depends(get_db)) -> TwinOut:
    """Enter one tape-measured distance between two picked points; the whole twin is rescaled (±2 % target)."""
    twin = twin_or_404(db, p, twin_id)
    if twin.status not in ("review", "draft", "published"):
        raise HTTPException(status.HTTP_409_CONFLICT, f"the twin is {twin.status}")
    try:
        factor = apply_scale_correction(db, twin, body.p1, body.p2, body.true_length_m, p.id if p.user else None, p.org_id)
    except ValueError as e:
        raise unprocessable(str(e)) from None
    audit(db, "twin.scale", principal=p, request=request, target_type="twin", target_id=twin.id,
          space_id=twin.space_id, details={"factor": factor, "true_length_m": body.true_length_m})
    return twin_out(twin)


@router.post("/twins/{twin_id}/publish")
def publish(twin_id: str, request: Request, p: Principal = Depends(require("scan:review")),
            db: Session = Depends(get_db)) -> dict:
    twin = twin_or_404(db, p, twin_id)
    if twin.status != "review":
        raise HTTPException(status.HTTP_409_CONFLICT, f"only twins in review can be published (twin is {twin.status})")
    twin, baseline = publish_twin(db, twin, p.id if p.user else None)
    audit(db, "twin.publish", principal=p, request=request, target_type="twin", target_id=twin.id,
          space_id=twin.space_id)
    return {"twin": twin_out(twin).model_dump(mode="json"), "baseline_option_id": baseline.id}


@router.get("/twins/{twin_id}/dimensions")
def dimensions(twin_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> dict:
    twin = twin_or_404(db, p, twin_id)
    return twin.dimension_report or {}


@router.post("/twins/{twin_id}/change-detection", status_code=202)
def change_detection(twin_id: str, body: dict, p: Principal = Depends(require("scan:upload")),
                     db: Session = Depends(get_db)) -> dict:
    """Compare a newer scan (or a CCTV snapshot) with the twin and flag moved/added/removed objects (DT-FR-17)."""
    twin = twin_or_404(db, p, twin_id)
    scan_id, camera_id = body.get("scan_id"), body.get("camera_id")
    if not scan_id and not camera_id:
        raise unprocessable("scan_id or camera_id is required")
    job = enqueue(db, "twin.change_detection", {"twin_id": twin.id, "scan_id": scan_id, "camera_id": camera_id},
                  org_id=p.org_id, space_id=twin.space_id)
    return {"job_id": job.id}


@router.post("/twins/{twin_id}/scans/{scan_id}/align", status_code=202)
def align_scan(twin_id: str, scan_id: str, body: dict, p: Principal = Depends(require("scan:review")),
               db: Session = Depends(get_db)) -> dict:
    """Multi-room / multi-floor stitching (DT-FR-16): rough transform from the UI, refined by ICP in a job."""
    twin = twin_or_404(db, p, twin_id)
    scan = db.get(Scan, scan_id)
    if scan is None or scan.space_id != twin.space_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "scan not found")
    init = body.get("transform")
    if init is not None and (not isinstance(init, list) or len(init) != 16):
        raise unprocessable("transform must be a row-major 4x4 matrix (16 numbers)")
    job = enqueue(db, "twin.stitch", {"twin_id": twin.id, "scan_id": scan.id, "transform": init,
                                      "level_id": body.get("level_id", scan.level_id), "refine": body.get("refine", True)},
                  org_id=p.org_id, space_id=twin.space_id)
    return {"job_id": job.id}
