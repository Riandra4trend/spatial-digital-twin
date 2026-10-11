"""Durable job queue stored in the database.

* ``enqueue`` records a job; with ``SDT_JOB_BACKEND=temporal`` it also starts a Temporal workflow that executes
  the same handler (the table stays the source of truth for status shown in the UI).
* Workers ``claim`` jobs atomically (UPDATE … WHERE status='queued'), heartbeat while running, and stale jobs
  (worker died) are re-queued or failed.
"""
from __future__ import annotations

import importlib
import logging
import time
import traceback
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import SessionLocal
from ..models import Job

log = logging.getLogger("sdt.jobs")

# kind -> "module:function". Imported lazily so the API process does not load ML/simulation stacks.
HANDLERS: dict[str, str] = {
    "scan.process": "app.pipeline.run:process_scan_job",
    "twin.splat": "app.pipeline.splat:train_splat_job",
    "twin.change_detection": "app.pipeline.change_detection:change_detection_job",
    "twin.stitch": "app.pipeline.stitching:stitch_scan_job",
    "sim.run": "app.services.simulation:run_simulation_job",
    "options.generate": "app.optimizer.layout_opt:generate_options_job",
    "floorplan.parse": "app.services.floorplans:parse_floorplan_job",
    "camera.autocalibrate": "app.live.calibration:autocalibrate_job",
    "samples.load": "app.samples.load:load_sample_job",        # real sample data -> spaces, scans, cameras
    "models.download": "app.samples.load:download_model_job",  # optional model files -> data_dir/models
}

FAILURE_HOOKS: dict[str, str] = {
    "scan.process": "app.pipeline.run:on_scan_job_failed",
    "sim.run": "app.services.simulation:on_simulation_job_failed",
    "floorplan.parse": "app.services.floorplans:on_floorplan_job_failed",
    "camera.autocalibrate": "app.live.calibration:on_autocalibrate_failed",
}

GPU_KINDS = {"scan.process", "twin.splat", "camera.autocalibrate", "twin.stitch"}


class JobCancelled(Exception):
    pass


class RetryableError(Exception):
    """Raise from a handler for transient failures (network, model download) to allow a retry."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _resolve(path: str) -> Callable[..., Any]:
    mod, fn = path.split(":")
    return getattr(importlib.import_module(mod), fn)


def enqueue(db: Session, kind: str, payload: dict[str, Any], *, priority: int = 100, org_id: str | None = None,
            space_id: str | None = None, max_attempts: int = 2, commit: bool = True) -> Job:
    if kind not in HANDLERS:
        raise ValueError(f"unknown job kind {kind}")
    job = Job(kind=kind, payload=payload, resource="gpu" if kind in GPU_KINDS else "cpu", priority=priority,
              org_id=org_id, space_id=space_id, max_attempts=max_attempts)
    db.add(job)
    if commit:
        db.commit()
        if get_settings().job_backend == "temporal":
            from .temporal_backend import start_job_workflow

            start_job_workflow(job.id, job.resource)
    return job


def cancel(db: Session, job_id: str) -> Job | None:
    job = db.get(Job, job_id)
    if job is None:
        return None
    if job.status == "queued":
        job.status, job.finished_at = "cancelled", _now()
    elif job.status == "running":
        job.cancel_requested = True
    db.commit()
    return job


def claim(worker_id: str, resources: list[str]) -> str | None:
    with SessionLocal() as db:
        for _ in range(5):
            cand = db.scalars(
                select(Job.id).where(Job.status == "queued", Job.resource.in_(resources))
                .order_by(Job.priority, Job.created_at).limit(1)
            ).first()
            if cand is None:
                return None
            now = _now()
            res = db.execute(
                update(Job).where(Job.id == cand, Job.status == "queued")
                .values(status="running", locked_by=worker_id, started_at=now, heartbeat_at=now,
                        attempts=Job.attempts + 1, error=None)
            )
            db.commit()
            if res.rowcount == 1:
                return cand
        return None


def claim_specific(job_id: str, worker_id: str) -> bool:
    """Claim one known job (Temporal activities execute the job they were started for)."""
    with SessionLocal() as db:
        now = _now()
        res = db.execute(
            update(Job).where(Job.id == job_id, Job.status == "queued")
            .values(status="running", locked_by=worker_id, started_at=now, heartbeat_at=now,
                    attempts=Job.attempts + 1, error=None)
        )
        db.commit()
        return res.rowcount == 1


def requeue_stale() -> int:
    s = get_settings()
    cutoff = _now() - timedelta(seconds=s.job_stale_after_s)
    n = 0
    with SessionLocal() as db:
        stale = db.scalars(select(Job).where(Job.status == "running", Job.heartbeat_at < cutoff)).all()
        for job in stale:
            if job.attempts < job.max_attempts:
                job.status, job.locked_by = "queued", None
                job.message = "re-queued after the worker stopped responding"
            else:
                job.status, job.finished_at = "failed", _now()
                job.error = "worker stopped responding (heartbeat lost)"
                _run_failure_hook(job)
            n += 1
        db.commit()
    return n


class JobContext:
    """Handed to job handlers: payload access, throttled progress reporting and cooperative cancellation."""

    def __init__(self, job_id: str, kind: str, payload: dict[str, Any], attempt: int) -> None:
        self.job_id, self.kind, self.payload, self.attempt = job_id, kind, payload, attempt
        self._last = 0.0
        self.progress_listeners: list[Callable[[float, str | None, str | None], None]] = []

    def progress(self, value: float, stage: str | None = None, message: str | None = None, force: bool = False) -> None:
        now = time.monotonic()
        for cb in self.progress_listeners:
            cb(value, stage, message)
        if not force and now - self._last < 0.5:
            return
        self._last = now
        with SessionLocal() as db:
            job = db.get(Job, self.job_id)
            if job is None:
                return
            job.progress = max(0.0, min(1.0, float(value)))
            if stage:
                job.stage = stage
            if message:
                job.message = message[:500]
            job.heartbeat_at = _now()
            cancel = job.cancel_requested
            db.commit()
        if cancel:
            raise JobCancelled()

    def check_cancel(self) -> None:
        with SessionLocal() as db:
            job = db.get(Job, self.job_id)
            if job is not None and job.cancel_requested:
                raise JobCancelled()


def _run_failure_hook(job: Job) -> None:
    hook = FAILURE_HOOKS.get(job.kind)
    if not hook:
        return
    try:
        _resolve(hook)(job.payload, job.error or "failed")
    except Exception:  # pragma: no cover - defensive
        log.exception("failure hook for %s crashed", job.kind)


def execute(job_id: str) -> str:
    """Run a claimed job to completion. Returns the final status."""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            return "missing"
        kind, payload, attempt, max_attempts = job.kind, dict(job.payload), job.attempts, job.max_attempts
    ctx = JobContext(job_id, kind, payload, attempt)
    status, result, error = "done", None, None
    try:
        handler = _resolve(HANDLERS[kind])
        result = handler(ctx)
    except JobCancelled:
        status = "cancelled"
    except RetryableError as e:
        status = "queued" if attempt < max_attempts else "failed"
        error = f"{type(e).__name__}: {e}"
    except Exception as e:  # noqa: BLE001 - every failure must be recorded
        log.exception("job %s (%s) failed", job_id, kind)
        status = "failed"
        error = f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=8)}"
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            return status
        job.status = status
        job.error = error
        job.locked_by = None if status != "done" else job.locked_by
        if status in ("done", "failed", "cancelled"):
            job.finished_at = _now()
        if status == "done":
            job.progress = 1.0
            job.result = result if isinstance(result, dict) else ({"value": result} if result is not None else None)
        db.commit()
        if status in ("failed", "cancelled"):
            _run_failure_hook(job)
    return status
