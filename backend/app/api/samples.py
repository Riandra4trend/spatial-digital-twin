"""Real sample data (a real office scan, its walkthrough video and photos, real CCTV clips) and the optional model
files. Loading and downloading are queued jobs (``samples.load``, ``models.download``; see ``samples/load.py``)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from ..audit import audit
from ..db import get_db
from ..jobs.queue import enqueue
from ..samples import catalog
from ..samples.load import MODEL_JOB, SAMPLE_JOB, active_job, model_states, sample_space, sample_states
from ..schemas.samples import JobQueued, ModelOut, SampleLoadIn, SampleOut
from ..security import Principal, get_user, require

router = APIRouter(tags=["samples"])


def require_admin(p: Principal = Depends(get_user)) -> Principal:
    """Installing model files changes the whole server: administrators only."""
    if not p.can("*"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only administrators can install model files")
    return p


@router.get("/samples", response_model=list[SampleOut])
def list_samples(p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> list[dict]:
    """Every sample with licence, attribution and its state in your organisation."""
    return sample_states(db, p.org_id)


@router.post("/samples/{sample_id}/load", response_model=JobQueued, status_code=202)
def load_sample(sample_id: str, request: Request, body: SampleLoadIn | None = None,
                p: Principal = Depends(require("space:create")), db: Session = Depends(get_db)) -> dict:
    """Download (once), prepare and load a sample into its demo space; poll ``GET /jobs/{job_id}``. Loading again is
    safe: the space, scan or camera is reused. ``publish`` (default true) publishes a scanned twin once processed."""
    try:
        sample = catalog.get_sample(sample_id)
    except KeyError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sample not found") from None
    publish = True if body is None else body.publish
    job = active_job(db, SAMPLE_JOB, p.org_id, "sample_id", sample.id)
    if job is None:
        space = sample_space(db, p.org_id, sample)
        job = enqueue(db, SAMPLE_JOB, {"sample_id": sample.id, "org_id": p.org_id,
                                       "user_id": p.id if p.user else None, "publish": publish},
                      org_id=p.org_id, space_id=space.id if space is not None else None)
        audit(db, "sample.load", principal=p, request=request, target_type="sample", target_id=sample.id,
              space_id=space.id if space is not None else None, details={"job_id": job.id, "publish": publish})
    return {"job_id": job.id}


@router.get("/system/models", response_model=list[ModelOut], tags=["admin"])
def list_models(p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> list[dict]:
    """The optional model files (person detector, face blur, depth from one photo) and whether they are installed."""
    return model_states(db, p.org_id)


@router.post("/system/models/{model_id}/download", response_model=JobQueued, status_code=202, tags=["admin"])
def download_model(model_id: str, request: Request, p: Principal = Depends(require_admin),
                   db: Session = Depends(get_db)) -> dict:
    """Download a model file into the server's model folder (checksum-verified; an installed file is re-verified).
    The detectors pick it up without a restart."""
    try:
        model = catalog.get_model(model_id)
    except KeyError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "model not found") from None
    job = active_job(db, MODEL_JOB, p.org_id, "model_id", model.id)
    if job is None:
        job = enqueue(db, MODEL_JOB, {"model_id": model.id}, org_id=p.org_id)
        audit(db, "model.download", principal=p, request=request, target_type="model", target_id=model.id,
              details={"job_id": job.id, "bytes": model.file.size})
    return {"job_id": job.id}
