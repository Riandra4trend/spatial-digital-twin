from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..db import get_db
from ..jobs.queue import cancel as cancel_job
from ..jobs.queue import enqueue
from ..models import Job, Scan, Space, Twin
from ..schemas.api import CaptureHints, ScanCreated, ScanCreateIn, ScanOut, UploadFileState, UploadSession
from ..security import Principal, get_user, require
from ..services.purge import purge_scan_data
from ..services.uploads import (
    PHOTO_NAME_RE, UploadError, append_chunk, check_scan_files, content_type, probe_photo, probe_video, received_bytes,
    sha256_file, staging_path, validate_depth_zip, validate_frames_jsonl, validate_manifest, validate_scale_reference,
)
from ..storage import file_url, get_storage
from .deps import scan_or_404, space_or_404, unprocessable

router = APIRouter(tags=["scans"])


def _upload_state(scan: Scan) -> UploadSession:
    return UploadSession(
        chunk_size=get_settings().upload_chunk_size,
        files=[UploadFileState(name=f["name"], size=f["size"], received=received_bytes(scan.id, f["name"])
                               if scan.status == "uploading" else f["size"]) for f in scan.files],
    )


def _capture_hints(body: ScanCreateIn) -> dict | None:
    hints = body.capture_hints
    raw = (body.manifest or {}).get("capture_hints")
    if hints is None and raw is not None:
        try:
            hints = CaptureHints.model_validate(raw)
        except ValidationError as e:
            raise unprocessable("invalid capture hints", code="capture_hints_invalid",
                                problems=[f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors()])
    return hints.model_dump(exclude_none=True) if hints is not None else None


@router.post("/spaces/{space_id}/scans", response_model=ScanCreated, status_code=201)
def create_scan(space_id: str, body: ScanCreateIn, request: Request, p: Principal = Depends(require("scan:upload")),
                db: Session = Depends(get_db)) -> ScanCreated:
    space = space_or_404(db, p, space_id)
    if not body.owner_consent:
        raise unprocessable("the space owner's consent is required for every scan", code="consent_required")
    names = [f.name for f in body.files]
    if len(set(names)) != len(names):
        raise unprocessable("duplicate file names", code="duplicate_files")
    try:
        check_scan_files(body.kind, names)
    except UploadError as e:
        raise unprocessable(e.message, code=e.code, **e.extra) from None
    if body.kind == "phone_capture" and body.manifest is None:
        raise unprocessable("phone captures must include the manifest", code="manifest_required")
    if body.manifest is not None and body.kind != "photo_set":
        problems = validate_manifest(body.manifest)
        if problems:
            raise unprocessable("invalid manifest", problems=problems)
    manifest = dict(body.manifest or {})
    hints = _capture_hints(body)
    if hints:
        manifest["capture_hints"] = hints
    else:
        manifest.pop("capture_hints", None)
    scale_ref = body.scale_reference or manifest.get("scale_reference")
    if scale_ref:
        problems = validate_scale_reference(scale_ref)
        if problems:
            raise unprocessable("invalid scale reference", problems=problems)
    total = sum(f.size for f in body.files)
    if total > get_settings().max_upload_bytes:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE,
                            f"upload is {total / 1e9:.1f} GB; the limit is {get_settings().max_upload_bytes / 1e9:.1f} GB")
    if body.twin_id:
        twin = db.get(Twin, body.twin_id)
        if twin is None or twin.space_id != space.id:
            raise unprocessable("twin_id does not belong to this space")
    scan = Scan(space_id=space.id, twin_id=body.twin_id, kind=body.kind, status="uploading", manifest=manifest,
                files=[{"name": f.name, "size": f.size, "sha256": f.sha256} for f in body.files],
                scale_reference=scale_ref, level_id=body.level_id, owner_consent=True,
                created_by=p.id if p.user else None)
    db.add(scan)
    db.commit()
    audit(db, "scan.create", principal=p, request=request, target_type="scan", target_id=scan.id, space_id=space.id,
          details={"kind": body.kind, "bytes": total, "files": len(names)})
    return ScanCreated(scan=ScanOut.model_validate(scan), upload=_upload_state(scan))


@router.get("/scans/{scan_id}/upload", response_model=UploadSession)
def upload_state(scan_id: str, p: Principal = Depends(require("scan:upload")), db: Session = Depends(get_db)):
    return _upload_state(scan_or_404(db, p, scan_id))


@router.put("/scans/{scan_id}/files/{name}")
async def upload_chunk(scan_id: str, name: str, offset: int, request: Request,
                       p: Principal = Depends(require("scan:upload")), db: Session = Depends(get_db)):
    scan = scan_or_404(db, p, scan_id)
    if scan.status != "uploading":
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "not_uploading", "message": f"scan is {scan.status}"})
    decl = next((f for f in scan.files if f["name"] == name), None)
    if decl is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"file {name} was not declared for this scan")
    if offset < 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "offset must be >= 0")
    limit = get_settings().upload_chunk_size
    buf = bytearray()
    async for part in request.stream():
        buf.extend(part)
        if len(buf) > limit:
            return JSONResponse({"detail": {"code": "chunk_too_large", "message": f"max {limit} bytes per chunk"}},
                                status_code=413)
    try:
        received = append_chunk(scan.id, name, int(decl["size"]), offset, bytes(buf))
    except UploadError as e:
        return JSONResponse({"detail": {"code": e.code, "message": e.message, **e.extra}}, status_code=e.status)
    return {"name": name, "size": decl["size"], "received": received, "complete": received == decl["size"]}


@router.post("/scans/{scan_id}/complete", response_model=ScanOut)
def complete_upload(scan_id: str, request: Request, p: Principal = Depends(require("scan:upload")),
                    db: Session = Depends(get_db)) -> Scan:
    scan = scan_or_404(db, p, scan_id)
    if scan.status != "uploading":
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "not_uploading", "message": f"scan is {scan.status}"})
    missing = [f["name"] for f in scan.files if received_bytes(scan.id, f["name"]) != f["size"]]
    if missing:
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "incomplete", "message": "files are incomplete",
                                                       "files": missing})
    quality: dict = dict(scan.quality or {})
    photos: list[dict] = []
    try:
        for f in scan.files:
            path = staging_path(scan.id, f["name"])
            if f.get("sha256") and sha256_file(path).lower() != f["sha256"].lower():
                raise UploadError(422, "checksum_mismatch", f"{f['name']} does not match its SHA-256; upload it again")
            if PHOTO_NAME_RE.match(f["name"]):
                photos.append(probe_photo(path, f["name"]))
            elif f["name"].lower().startswith("video."):
                quality["video"] = probe_video(path)
            elif f["name"] == "frames.jsonl":
                quality["frames"] = validate_frames_jsonl(path)
            elif f["name"] == "depth.zip":
                quality["depth"] = validate_depth_zip(path)
            elif f["name"] == "manifest.json":
                try:
                    manifest = json.loads(path.read_text(encoding="utf-8"))
                except (ValueError, UnicodeDecodeError):
                    raise UploadError(422, "manifest_invalid", "manifest.json is not valid JSON") from None
                problems = validate_manifest(manifest)
                if problems:
                    raise UploadError(422, "manifest_invalid", "; ".join(problems))
                hints = (scan.manifest or {}).get("capture_hints")
                scan.manifest = {**manifest, "capture_hints": hints} if hints else manifest
                if manifest.get("scale_reference") and not scan.scale_reference:
                    scan.scale_reference = manifest["scale_reference"]
    except UploadError as e:
        if e.code == "checksum_mismatch":
            for f in scan.files:  # restart the corrupted file from zero
                if e.message.startswith(f["name"]):
                    staging_path(scan.id, f["name"]).unlink(missing_ok=True)
        raise HTTPException(e.status, {"code": e.code, "message": e.message, **e.extra}) from None
    if photos:
        quality["photos"] = photos
    store = get_storage()
    files = []
    for f in scan.files:
        key = f"scans/{scan.id}/raw/{f['name']}"
        store.put_file(key, staging_path(scan.id, f["name"]), content_type(f["name"]), move=True)
        files.append({**f, "key": key})
    scan.files = files
    scan.quality = quality
    scan.status, scan.stage, scan.progress = "queued", "queued", 0.0
    db.commit()
    job = enqueue(db, "scan.process", {"scan_id": scan.id}, org_id=p.org_id, space_id=scan.space_id)
    scan.quality = {**quality, "job_id": job.id}
    db.commit()
    audit(db, "scan.upload_complete", principal=p, request=request, target_type="scan", target_id=scan.id,
          space_id=scan.space_id)
    return scan


@router.get("/scans/{scan_id}", response_model=ScanOut)
def get_scan(scan_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> Scan:
    return scan_or_404(db, p, scan_id)


@router.get("/spaces/{space_id}/scans", response_model=list[ScanOut])
def list_scans(space_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> list[Scan]:
    space_or_404(db, p, space_id)
    return list(db.scalars(select(Scan).where(Scan.space_id == space_id).order_by(Scan.created_at.desc())))


@router.post("/scans/{scan_id}/retry", response_model=ScanOut)
def retry_scan(scan_id: str, p: Principal = Depends(require("scan:upload")), db: Session = Depends(get_db)) -> Scan:
    scan = scan_or_404(db, p, scan_id)
    if scan.status not in ("failed", "cancelled"):
        raise HTTPException(status.HTTP_409_CONFLICT, f"only failed or cancelled scans can be retried (scan is {scan.status})")
    if scan.data_deleted_at is not None or not all(f.get("key") for f in scan.files):
        raise HTTPException(status.HTTP_409_CONFLICT, "the raw data of this scan was deleted; upload a new scan")
    get_storage().delete_prefix(f"scans/{scan.id}/lab/")  # the Pipeline Lab starts over with the new run
    scan.status, scan.stage, scan.progress, scan.error = "queued", "queued", 0.0, None
    scan.quality = {k: v for k, v in (scan.quality or {}).items() if k != "lab"}
    db.commit()
    job = enqueue(db, "scan.process", {"scan_id": scan.id}, org_id=p.org_id, space_id=scan.space_id)
    scan.quality = {**(scan.quality or {}), "job_id": job.id}
    db.commit()
    return scan


@router.post("/scans/{scan_id}/cancel", response_model=ScanOut)
def cancel_scan(scan_id: str, p: Principal = Depends(require("scan:upload")), db: Session = Depends(get_db)) -> Scan:
    scan = scan_or_404(db, p, scan_id)
    if scan.status in ("uploading",):
        scan.status = "cancelled"
    elif scan.status in ("queued", "processing"):
        job_id = (scan.quality or {}).get("job_id")
        if job_id:
            cancel_job(db, job_id)
        scan.status = "cancelled" if scan.status == "queued" else "cancelling"
    else:
        raise HTTPException(status.HTTP_409_CONFLICT, f"scan is {scan.status}")
    db.commit()
    return scan


@router.delete("/scans/{scan_id}", status_code=204)
def delete_scan_data(scan_id: str, request: Request, p: Principal = Depends(require("scan:delete")),
                     db: Session = Depends(get_db)) -> None:
    """Delete raw video, poses, depth and stored frames (privacy). The reviewed twin geometry stays."""
    scan = scan_or_404(db, p, scan_id)
    job_id = (scan.quality or {}).get("job_id")
    if job_id and scan.status in ("queued", "processing"):
        cancel_job(db, job_id)
    n = purge_scan_data(db, scan)
    audit(db, "scan.delete_data", principal=p, request=request, target_type="scan", target_id=scan.id,
          space_id=scan.space_id, details={"files_removed": n})


@router.get("/scans/{scan_id}/frames")
def scan_frames(scan_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> dict:
    """Keyframe thumbnails for the review step (people masked and faces blurred before storage)."""
    scan = scan_or_404(db, p, scan_id)
    keys = (scan.quality or {}).get("thumbnails", [])
    store = get_storage()
    return {"frames": [{"key": k, "url": file_url(k)} for k in keys if store.exists(k)]}


@router.get("/scans/{scan_id}/job")
def scan_job(scan_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> dict:
    scan = scan_or_404(db, p, scan_id)
    job_id = (scan.quality or {}).get("job_id")
    job = db.get(Job, job_id) if job_id else None
    if job is None:
        return {"job": None}
    return {"job": {"id": job.id, "status": job.status, "progress": job.progress, "stage": job.stage,
                    "message": job.message, "attempts": job.attempts,
                    "started_at": job.started_at.isoformat() if job.started_at else None,
                    "heartbeat_at": job.heartbeat_at.isoformat() if job.heartbeat_at else None,
                    "now": datetime.now(timezone.utc).isoformat()}}


@router.get("/scans/{scan_id}/lab")
def scan_lab(scan_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> dict:
    """Pipeline Lab: every processing stage with its real intermediate artifacts (signed relative URLs) and the
    final verdict. Stages the run has not reached are "pending", so the timeline is complete from the first poll."""
    from ..pipeline.lab import lab_response

    scan = scan_or_404(db, p, scan_id)
    job_id = (scan.quality or {}).get("job_id")
    job = db.get(Job, job_id) if job_id else None
    return lab_response(scan, job, db.get(Space, scan.space_id))
