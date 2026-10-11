"""Load the real sample data into an organisation (``POST /samples/{id}/load`` or ``python -m app.samples load``).

Loading is idempotent. Spaces are found by name in the organisation and created when missing, and what a sample put
there is remembered in ``space.settings["sample"]["loaded"]``. Loading again reuses the scan or the camera (a failed
scan is retried, a deleted camera is created again) instead of making copies.

* **Scan samples** (``tum-office-rgbd``, ``tum-office-video``, ``tum-office-photos``) are converted once into upload
  files, cached next to the download (``<samples_dir>/<id>/bundle`` or ``…/extract``). They become scans through the
  same steps as a browser upload (``api/scans.py: create_scan`` + ``complete_upload``): the per-kind file rules, the
  probes filling ``scan.quality``, the raw files under ``scans/{id}/raw/``, then a ``scan.process`` job. A second
  ``samples.load`` job (``step: "finish"``, queued behind the scan) then compares the reconstructed camera path of the
  video and photo samples with the TUM motion-capture ground truth and, when asked, publishes the twin.
* **Camera samples** become ``file`` cameras that loop the clip, with ``CameraStream(enabled=True)``, a people-free
  still and, for the Intel clips, a hand-made plan and a preset calibration (``presets.py``).

``samples.load`` and ``models.download`` (the optional model files) are job kinds (``jobs/queue.py``); the state the
Samples page and the Engine room show comes from :func:`sample_states` and :func:`model_states`.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..db import SessionLocal
from ..jobs.queue import JobContext, RetryableError, enqueue
from ..models import Camera, CameraStream, Job, Organization, Scan, Space, Twin, User
from ..security import ROLE_PERMISSIONS, Principal
from ..storage import get_storage
from . import catalog, fetch, presets
from .catalog import Sample

log = logging.getLogger("sdt.samples")

SAMPLE_JOB = "samples.load"
MODEL_JOB = "models.download"
RECOMMENDED = "tum-office-rgbd"
ACTIVE = ("queued", "running")
SCAN_DONE = ("review", "failed", "cancelled")
FINISH_PRIORITY = 200        # workers take lower values first: the finish step runs after the scan it waits for
FINISH_POLL_S = 3.0
FINISH_MAX_WAIT_S = 6 * 3600
QUEUED_GRACE_S = 10.0        # the scan job is still queued after this: it is waiting behind us, so step aside
MAX_DEFERRALS = 30
VIDEO_TYPES = {"mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm", "avi": "video/x-msvideo",
               "mkv": "video/x-matroska"}
GT_REASON = "Camera path within"

Progress = Callable[[float, str, "str | None"], None]   # (fraction 0..1, stage, message)
_prepare_lock = threading.Lock()


class SampleLoadError(RuntimeError):
    """A sample could not be loaded; the message is shown to the user."""


def _noop(value: float, stage: str, message: str | None = None) -> None:
    pass


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def sample_info(s: Sample) -> dict[str, Any]:
    """Attribution and provenance of a sample (scan manifests, the Pipeline Lab input, space settings)."""
    return {"id": s.id, "title": s.title, "kind": s.kind, "licence": s.licence, "licence_url": s.licence_url,
            "attribution": s.attribution, "source_url": s.source_url}


# --------------------------------------------------------------------------------------------- space settings
def _sample_settings(space: Space) -> dict[str, Any]:
    st = (space.settings or {}).get("sample")
    return st if isinstance(st, dict) else {}


def _loaded(space: Space) -> dict[str, dict[str, Any]]:
    rec = _sample_settings(space).get("loaded")
    return rec if isinstance(rec, dict) else {}


def _remember(space: Space, sample: Sample, **fields: Any) -> None:
    """Record what a sample put into a space in ``space.settings["sample"]["loaded"]`` (a new dict: JSON columns do
    not track in-place changes); without fields only the attribution. The first sample loaded into a space writes
    the space-level attribution."""
    st = dict(_sample_settings(space))
    if not st.get("attribution"):
        st.update(licence=sample.licence, licence_url=sample.licence_url, attribution=sample.attribution,
                  source_url=sample.source_url)
    if sample.id in presets.PLANS:
        st["approximate_plan"] = True
    loaded = dict(st.get("loaded") or {})
    if fields:
        loaded[sample.id] = {**(loaded.get(sample.id) or {}), "title": sample.title, **fields}
    st["loaded"] = loaded
    space.settings = {**(space.settings or {}), "sample": st}


def _find_space(db: Session, org_id: str, name: str) -> Space | None:
    spaces = list(db.scalars(select(Space).where(Space.org_id == org_id, Space.name == name,
                                                 Space.deleted_at.is_(None)).order_by(Space.created_at)))
    marked = [s for s in spaces if _sample_settings(s)]
    return (marked or spaces or [None])[0]


def _space(db: Session, sample: Sample, org_id: str, user_id: str | None) -> tuple[Space, bool]:
    name = sample.space_name or sample.title
    space = _find_space(db, org_id, name)
    if space is not None:
        return space, False
    space = Space(org_id=org_id, name=name, type=sample.space_type, created_by=user_id,
                  **presets.SPACE_DEFAULTS.get(name, {}))
    db.add(space)
    _remember(space, sample)
    db.flush()
    return space, True


def _principal(db: Session, org_id: str, user_id: str | None) -> Principal | None:
    """The user a job acts for (audit entries); None when unknown or in another organisation."""
    user = db.get(User, user_id) if user_id else None
    if user is None or user.org_id != org_id:
        return None
    return Principal("user", org_id, user=user, permissions=set(ROLE_PERMISSIONS.get(user.role, set())))


# --------------------------------------------------------------------------------------------- preparing the files
@dataclass
class Prepared:
    files: dict[str, Path] = field(default_factory=dict)   # upload file name -> local file
    manifest: dict[str, Any] | None = None                 # capture bundles: manifest.json
    ground_truth: dict[str, Any] | None = None             # frame timestamps for the ground-truth check
    clip: Path | None = None                               # camera samples: the video to loop
    report: dict[str, Any] = field(default_factory=dict)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _replace_dir(tmp: Path, out: Path) -> None:
    shutil.rmtree(out, ignore_errors=True)
    os.replace(tmp, out)


def _fetch(sample: Sample, progress: Progress) -> dict[str, Path]:
    total = max(catalog.download_size(sample.id), 1)

    def on_bytes(done: int, _total: int | None) -> None:
        progress(0.6 * min(done / total, 1.0), "download", f"Getting the files: {done / 1e6:.1f} of {total / 1e6:.1f} MB")

    return fetch.fetch_sample(sample.id, progress=on_bytes)


def _video_source(sample: Sample, files: dict[str, Path]) -> tuple[str, Path]:
    """(owner sample id, path) of the video a walkthrough or camera sample is made from."""
    for owner, f in catalog.sample_files(sample.id):
        if Path(f.name).suffix.lower().lstrip(".") in VIDEO_TYPES and f.name in files:
            return owner, files[f.name]
    raise SampleLoadError(f"{sample.title}: the sample has no video file")


def _photo_count(owner: str) -> int:
    """Photos to cut from a walkthrough: the photo sample built on it decides (all samples share one extraction)."""
    for s in catalog.SAMPLES.values():
        if s.id == owner or owner in s.uses:
            if s.params.get("n_photos"):
                return int(s.params["n_photos"])
    return 36


def _prepare_rgbd(sample: Sample, files: dict[str, Path], progress: Progress) -> Prepared:
    from . import tum

    src = files.get(catalog.TUM_TGZ.name) or next(iter(files.values()))
    out = fetch.sample_dir(sample.id) / "bundle"
    fps = float(sample.params.get("fps", 10.0))
    report = _read_json(out / "conversion.json")
    if not (report and report.get("fps") == fps and all((out / n).is_file() for n in tum.BUNDLE_FILES)):
        tmp = out.with_name("bundle.part")
        shutil.rmtree(tmp, ignore_errors=True)
        progress(0.6, "prepare", "Converting the RGB-D sequence into a capture bundle")
        try:
            report = tum.convert_tum_rgbd(src, tmp, fps=fps,
                                          progress=lambda p, m: progress(0.6 + 0.3 * p, "prepare", m))
        except tum.ConversionError as e:
            raise SampleLoadError(f"{sample.title}: {e}") from None
        _replace_dir(tmp, out)
    manifest = _read_json(out / "manifest.json")
    if manifest is None:
        raise SampleLoadError(f"{sample.title}: the converted capture bundle has no manifest")
    summary = {k: report.get(k) for k in ("frames", "with_pose", "with_depth", "fps", "duration_s", "camera_height_m")}
    return Prepared(files={n: out / n for n in tum.BUNDLE_FILES}, manifest=manifest, report=summary)


def _prepare_walkthrough(sample: Sample, files: dict[str, Path], progress: Progress) -> Prepared:
    from . import tum

    owner, src = _video_source(sample, files)
    out = fetch.sample_dir(owner) / "extract"
    n = _photo_count(owner)
    gt = presets.GROUND_TRUTH.get(sample.id)
    res = _read_json(out / "extract.json")
    ok = (res is not None and (out / "video.mp4").is_file() and len(res.get("photos") or []) == n
          and all((out / "photos" / p["name"]).is_file() for p in res["photos"])
          and (gt is None or res.get("timestamps") == "exact"))
    if not ok:
        tmp = out.with_name("extract.part")
        shutil.rmtree(tmp, ignore_errors=True)
        progress(0.6, "prepare", "Cutting the video and picking sharp photos")
        try:
            res = tum.extract_video_and_photos(src, tmp, n, timestamps=gt.frame_timestamps() if gt else None,
                                               progress=lambda p, m: progress(0.6 + 0.3 * p, "prepare", m))
        except tum.ConversionError as e:
            raise SampleLoadError(f"{sample.title}: {e}") from None
        _replace_dir(tmp, out)
    assert res is not None
    photos = sorted(res["photos"], key=lambda p: p["name"])
    summary = {"frames": res.get("frames"), "fps": res.get("fps"), "photos": len(photos),
               "people_check": res.get("people_check")}
    if sample.scan_kind == "photo_set":
        prep = Prepared(files={p["name"]: out / "photos" / p["name"] for p in photos}, report=summary)
        stamps = [p.get("ts") for p in photos]
    else:
        prep = Prepared(files={"video.mp4": out / "video.mp4"}, report=summary)
        stamps = res.get("frame_timestamps")
    if gt is not None and isinstance(stamps, list) and any(t is not None for t in stamps):
        prep.ground_truth = {"dataset": gt.dataset, "timestamps": stamps}
    return prep


def prepare(sample: Sample, files: dict[str, Path], progress: Progress = _noop) -> Prepared:
    """Turn a sample's downloaded files into what gets uploaded (cached: a second load converts nothing)."""
    if sample.kind == "cctv":
        return Prepared(clip=_video_source(sample, files)[1])
    with _prepare_lock:
        if sample.kind == "rgbd_scan":
            return _prepare_rgbd(sample, files, progress)
        return _prepare_walkthrough(sample, files, progress)


# --------------------------------------------------------------------------------------------- scans
def _sample_scan(db: Session, space: Space, sample_id: str, rec: dict[str, Any]) -> Scan | None:
    scan = db.get(Scan, rec["scan_id"]) if rec.get("scan_id") else None
    if scan is not None and scan.space_id == space.id:
        return scan
    for s in db.scalars(select(Scan).where(Scan.space_id == space.id).order_by(Scan.created_at.desc())):
        if ((s.manifest or {}).get("sample") or {}).get("id") == sample_id:
            return s
    return None


def _create_scan(db: Session, sample: Sample, space: Space, prep: Prepared, user_id: str | None, org_id: str,
                 pr: Principal | None) -> Scan:
    """A scan made the way ``create_scan`` + ``complete_upload`` make one from a browser upload."""
    from ..services.uploads import (
        PHOTO_NAME_RE, UploadError, check_scan_files, content_type, probe_photo, probe_video, sha256_file,
        validate_depth_zip, validate_frames_jsonl, validate_manifest,
    )

    kind = sample.scan_kind or "video_upload"
    names = sorted(prep.files)
    try:
        check_scan_files(kind, names)
    except UploadError as e:
        raise SampleLoadError(f"{sample.title}: {e.message}") from None
    if prep.manifest is not None and kind != "photo_set":
        problems = validate_manifest(prep.manifest)
        if problems:
            raise SampleLoadError(f"{sample.title}: invalid manifest ({'; '.join(problems)})")
    decl = [{"name": n, "size": prep.files[n].stat().st_size, "sha256": sha256_file(prep.files[n])} for n in names]
    total = sum(f["size"] for f in decl)
    if total > get_settings().max_upload_bytes:
        raise SampleLoadError(f"{sample.title}: {total / 1e9:.1f} GB is above this server's upload limit")
    manifest: dict[str, Any] = {**(prep.manifest or {}), "capture_hints": {"source": "sample"},
                                "sample": sample_info(sample)}
    if prep.ground_truth:
        manifest["ground_truth"] = prep.ground_truth
    scan = Scan(space_id=space.id, kind=kind, status="uploading", manifest=manifest, files=decl,
                scale_reference=manifest.get("scale_reference"), owner_consent=True, created_by=user_id)
    db.add(scan)
    db.commit()
    audit(db, "scan.create", principal=pr, org_id=org_id, target_type="scan", target_id=scan.id, space_id=space.id,
          details={"kind": kind, "bytes": total, "files": len(decl), "sample": sample.id})

    quality: dict[str, Any] = {}
    photos: list[dict[str, Any]] = []
    try:
        for f in decl:
            name, path = f["name"], prep.files[f["name"]]
            if PHOTO_NAME_RE.match(name):
                photos.append(probe_photo(path, name))
            elif name.lower().startswith("video."):
                quality["video"] = probe_video(path)
            elif name == "frames.jsonl":
                quality["frames"] = validate_frames_jsonl(path)
            elif name == "depth.zip":
                quality["depth"] = validate_depth_zip(path)
    except UploadError as e:
        scan.status, scan.error = "failed", e.message
        db.commit()
        raise SampleLoadError(f"{sample.title}: {e.message}") from None
    if photos:
        quality["photos"] = photos
    store = get_storage()
    files = []
    for f in decl:
        key = f"scans/{scan.id}/raw/{f['name']}"
        store.put_file(key, prep.files[f["name"]], content_type(f["name"]))  # a copy: the cache serves the next load
        files.append({**f, "key": key})
    scan.files = files
    scan.quality = quality
    scan.status, scan.stage, scan.progress = "queued", "queued", 0.0
    db.commit()
    job = enqueue(db, "scan.process", {"scan_id": scan.id}, org_id=org_id, space_id=space.id)
    scan.quality = {**quality, "job_id": job.id}
    db.commit()
    audit(db, "scan.upload_complete", principal=pr, org_id=org_id, target_type="scan", target_id=scan.id,
          space_id=space.id, details={"sample": sample.id})
    return scan


def _retry_scan(db: Session, scan: Scan, org_id: str) -> None:
    """What ``POST /scans/{id}/retry`` does: a fresh Pipeline Lab run on the same raw files."""
    get_storage().delete_prefix(f"scans/{scan.id}/lab/")
    scan.status, scan.stage, scan.progress, scan.error = "queued", "queued", 0.0, None
    scan.quality = {k: v for k, v in (scan.quality or {}).items() if k not in ("lab", "ground_truth")}
    db.commit()
    job = enqueue(db, "scan.process", {"scan_id": scan.id}, org_id=org_id, space_id=scan.space_id)
    scan.quality = {**(scan.quality or {}), "job_id": job.id}
    db.commit()


def _finish_job(db: Session, org_id: str, scan_id: str) -> Job | None:
    for job in db.scalars(select(Job).where(Job.kind == SAMPLE_JOB, Job.org_id == org_id, Job.status.in_(ACTIVE))):
        p = job.payload or {}
        if p.get("step") == "finish" and p.get("scan_id") == scan_id:
            return job
    return None


def _stuck(db: Session, scan: Scan) -> bool:
    """Queued or processing, but its job is gone or over (e.g. cancelled from the jobs list, which runs no hook)."""
    if scan.status not in ("queued", "processing"):
        return False
    job_id = (scan.quality or {}).get("job_id")
    job = db.get(Job, job_id) if job_id else None
    return job is None or job.status in ("done", "failed", "cancelled")


def _load_scan_sample(db: Session, sample: Sample, space: Space, prep: Prepared, user_id: str | None, org_id: str,
                      publish: bool, pr: Principal | None) -> dict[str, Any]:
    scan = _sample_scan(db, space, sample.id, _loaded(space).get(sample.id) or {})
    intact = (scan is not None and scan.data_deleted_at is None and bool(scan.files)
              and all(f.get("key") for f in scan.files))
    retry = scan is not None and intact and (scan.status in ("failed", "cancelled") or _stuck(db, scan))
    if scan is not None and intact and not retry and scan.status != "uploading":
        action = "kept"  # queued, processing or processed already
    elif scan is not None and retry:
        _retry_scan(db, scan, org_id)
        action = "retried"
    else:
        if scan is not None and scan.status == "uploading":  # an earlier load stopped half-way
            scan.status = "cancelled"
            db.commit()
        scan = _create_scan(db, sample, space, prep, user_id, org_id, pr)
        action = "created"
    _remember(space, sample, scan_id=scan.id, loaded_at=_now_iso(), publish=publish)
    db.commit()
    finish = _finish_job(db, org_id, scan.id)
    if finish is None or (publish and not (finish.payload or {}).get("publish")):
        finish = enqueue(db, SAMPLE_JOB, {"sample_id": sample.id, "org_id": org_id, "user_id": user_id,
                                          "publish": publish, "step": "finish", "scan_id": scan.id},
                         priority=FINISH_PRIORITY, org_id=org_id, space_id=space.id)
    return {"scan_id": scan.id, "scan_status": scan.status, "scan_job_id": (scan.quality or {}).get("job_id"),
            "finish_job_id": finish.id, "action": action, "prepared": prep.report}


# --------------------------------------------------------------------------------------------- cameras
def preset_calibration(sample_id: str, preset: presets.CameraPreset) -> dict[str, Any]:
    """The calibration dict of a sample camera, shaped like a manual calibration (editable in the wizard)."""
    from ..live.homography import fit_homography

    img = [list(p) for p in preset.image_points]
    floor = [list(p) for p in preset.floor_points]
    fit = fit_homography(img, floor)
    return {**fit, "method": "manual", "preset": sample_id, "approximate": True, "notes": preset.notes,
            "image_points": img, "floor_points": floor, "calibrated_at": datetime.now(timezone.utc).isoformat(),
            "image_size": list(preset.image_size)}


def _store_still(camera_id: str, clip: Path) -> bool:
    """A people-free still for calibration (median of frames over the clip, heads and faces blurred), like
    ``POST /cameras/{id}/still``."""
    from ..live.streams import anonymize, capture_frames, encode_jpeg, median_frame, streams

    try:
        frames = capture_frames(str(clip), True, n=15)
    except ValueError as e:
        log.warning("no still for sample camera %s: %s", camera_id, e)
        return False
    img = median_frame(frames)
    det = streams.detector()
    boxes = None
    if det is not None:
        try:
            boxes = det.detect(img, conf=0.3)
        except Exception as e:  # noqa: BLE001 - the still is a convenience
            log.warning("person detection on a sample still failed: %s", e)
    safe, _ = anonymize(img, boxes)
    get_storage().put_bytes(f"cameras/{camera_id}/still.jpg", encode_jpeg(safe, 90), "image/jpeg")
    return True


def _ensure_plan(db: Session, sample: Sample, space: Space, user_id: str | None, org_id: str,
                 pr: Principal | None) -> str | None:
    """The hand-made plan of a camera sample's space as its published twin (kept when the space has any twin)."""
    make = presets.PLANS.get(sample.id)
    twin = db.scalar(select(Twin).where(Twin.space_id == space.id).order_by(Twin.version.desc()))
    if twin is not None or make is None:
        return twin.id if twin is not None else None
    from ..services.twins import create_manual_twin

    twin, _ = create_manual_twin(db, space, make(), user_id)
    audit(db, "twin.create", principal=pr, org_id=org_id, target_type="twin", target_id=twin.id, space_id=space.id,
          details={"sample": sample.id, "approximate": True})
    return twin.id


def _load_camera_sample(db: Session, sample: Sample, space: Space, clip: Path, user_id: str | None, org_id: str,
                        pr: Principal | None) -> dict[str, Any]:
    from ..live.streams import probe_video_file

    rec = _loaded(space).get(sample.id) or {}
    cam = db.get(Camera, rec["camera_id"]) if rec.get("camera_id") else None
    if cam is not None and cam.space_id != space.id:
        cam = None
    if cam is None:
        cam = db.scalar(select(Camera).where(Camera.space_id == space.id, Camera.source == "file",
                                             Camera.name == sample.title))
    try:
        info = probe_video_file(str(clip))
    except ValueError as e:
        raise SampleLoadError(f"{sample.title}: {e}") from None
    size = [int(info["width"]), int(info["height"])]
    preset = presets.CAMERA_PRESETS.get(sample.id)
    created = cam is None
    if cam is None:
        cam = Camera(space_id=space.id, name=sample.title, source="file", level_id="L0", image_size=size)
        db.add(cam)
        db.flush()
    row = db.get(CameraStream, cam.id)
    if row is None:
        row = CameraStream(camera_id=cam.id, enabled=True,
                           settings=dict(preset.settings if preset else presets.DEFAULT_CAMERA_SETTINGS))
        db.add(row)
    store = get_storage()
    ext = clip.suffix.lower().lstrip(".")
    if not (row.file_key and store.exists(row.file_key)):  # keep a video someone uploaded for this camera
        key = f"cameras/{cam.id}/loop.{ext}"
        store.put_file(key, clip, VIDEO_TYPES.get(ext))
        row.file_key = key
    row.enabled, row.last_error = True, None
    if not cam.image_size:
        cam.image_size = size
    still = store.exists(f"cameras/{cam.id}/still.jpg") or _store_still(cam.id, clip)
    calibrated = False
    current = cam.calibration or {}
    if preset is not None and (not current or current.get("preset") == sample.id):  # never replace a user's own
        fresh = preset_calibration(sample.id, preset)
        if any(current.get(k) != fresh[k] for k in ("image_points", "floor_points", "image_size")):
            cam.calibration = fresh
            cam.status = "calibrated" if fresh["quality"] != "poor" else "calibration_poor"
            calibrated = True
    note = preset.notes if preset is not None else presets.UNCALIBRATED_NOTES.get(sample.id)
    _remember(space, sample, camera_id=cam.id, loaded_at=_now_iso(), note=note)
    db.commit()
    if created:
        audit(db, "camera.create", principal=pr, org_id=org_id, target_type="camera", target_id=cam.id,
              space_id=space.id, details={"source": "file", "sample": sample.id})
    if calibrated:
        audit(db, "camera.calibrate", principal=pr, org_id=org_id, target_type="camera", target_id=cam.id,
              space_id=space.id, details={"method": "preset", "sample": sample.id,
                                          "rms_error_m": round(cam.calibration["rms_error_m"], 3)})
    from ..live.streams import streams

    if streams.running:  # the reader starts now instead of on the supervisor's next pass
        streams.reconcile(cam.id)
    return {"camera_id": cam.id, "camera_created": created, "calibrated": bool(cam.calibration),
            "still": bool(still), "video": info}


# --------------------------------------------------------------------------------------------- load
def load_sample(sample_id: str, org_id: str, user_id: str | None = None, *, publish: bool = False,
                progress: Progress | None = None) -> dict[str, Any]:
    """Download (or reuse), prepare and load one sample into an organisation. Scan samples return the queued
    ``scan.process`` job and the ``finish`` step queued behind it."""
    try:
        sample = catalog.get_sample(sample_id)
    except KeyError:
        raise SampleLoadError(f"unknown sample '{sample_id}'") from None
    report = progress or _noop
    report(0.0, "download", f"Getting {sample.title}")
    files = _fetch(sample, report)
    prep = prepare(sample, files, report)
    report(0.9, "create", "Creating the space")
    with SessionLocal() as db:
        if db.get(Organization, org_id) is None:
            raise SampleLoadError("the organisation does not exist")
        pr = _principal(db, org_id, user_id)
        space, created = _space(db, sample, org_id, user_id)
        db.commit()
        if created:
            audit(db, "space.create", principal=pr, org_id=org_id, target_type="space", target_id=space.id,
                  space_id=space.id, details={"sample": sample.id})
        out: dict[str, Any] = {"sample_id": sample.id, "space_id": space.id, "space_created": created}
        if sample.kind == "cctv":
            assert prep.clip is not None
            out["twin_id"] = _ensure_plan(db, sample, space, user_id, org_id, pr)
            out.update(_load_camera_sample(db, sample, space, prep.clip, user_id, org_id, pr))
        else:
            out.update(_load_scan_sample(db, sample, space, prep, user_id, org_id, publish, pr))
    report(1.0, "create", "Loaded")
    log.info("sample %s loaded into space %s: %s", sample.id, out["space_id"], out.get("action", "camera"))
    return out


# --------------------------------------------------------------------------------------------- finish
def _wait_for_scan(scan_id: str, progress: Progress, wait: bool, grace_s: float) -> str:
    """The scan's final status, or "deferred" when its job is still queued (we are blocking it on a single worker)."""
    started = time.monotonic()
    queued_since: float | None = None
    while True:
        with SessionLocal() as db:
            scan = db.get(Scan, scan_id)
            if scan is None:
                return "missing"
            status, scan_progress = scan.status, scan.progress or 0.0
            job_id = (scan.quality or {}).get("job_id")
            job = db.get(Job, job_id) if job_id else None
            job_status = job.status if job is not None else None
        if status in SCAN_DONE or job_status in (None, "done", "failed", "cancelled"):
            return status
        if not wait:
            return "deferred"
        if job_status == "queued":
            queued_since = queued_since or time.monotonic()
            if time.monotonic() - queued_since > grace_s:
                return "deferred"
        else:
            queued_since = None
        if time.monotonic() - started > FINISH_MAX_WAIT_S:
            raise SampleLoadError("the scan is still processing after 6 hours; load the sample again later")
        progress(min(0.9, float(scan_progress)), "finish", f"Waiting for the scan to be processed ({status})")
        time.sleep(FINISH_POLL_S)


def _trajectory(scan: Scan) -> dict[str, Any] | None:
    """The Pipeline Lab camera path of a scan (``{"cameras": [{"i", "t", "p", "d"}], "frame", "method"}``)."""
    lab = (scan.quality or {}).get("lab")
    stages = (lab.get("stages") or []) if isinstance(lab, dict) else []
    for st in stages:
        if st.get("name") != "reconstruction":
            continue
        for a in st.get("artifacts") or []:
            if a.get("kind") == "trajectory" and a.get("key"):
                try:
                    data = json.loads(get_storage().get_bytes(a["key"]))
                except (OSError, ValueError, KeyError) as e:
                    log.warning("cannot read the camera path of scan %s: %s", scan.id, e)
                    return None
                return data if isinstance(data, dict) else None
    return None


def ground_truth_check(scan: Scan, sample: Sample, cfg: presets.GroundTruth) -> tuple[dict[str, Any] | None, str]:
    """Absolute trajectory error (Sim(3) Umeyama alignment) of the reconstructed camera path against the motion-
    capture ground truth. Returns ``(result, why_not)``."""
    import numpy as np

    from . import tum

    data = _trajectory(scan)
    if not data or not data.get("cameras"):
        return None, "no camera path was reconstructed"
    if data.get("method") == "mono":
        return None, "a single-view depth estimate has no camera path to compare"
    stamps = ((scan.manifest or {}).get("ground_truth") or {}).get("timestamps")
    if not isinstance(stamps, list):
        return None, "the scan has no frame timestamps"
    ts, pos = [], []
    for c in data["cameras"]:
        i, p = c.get("i"), c.get("p")
        if isinstance(i, int) and 0 <= i < len(stamps) and stamps[i] is not None and isinstance(p, list) and len(p) == 3:
            ts.append(float(stamps[i]))
            pos.append([float(v) for v in p])
    if len(ts) < 3:
        return None, "fewer than 3 reconstructed cameras have a timestamp"
    try:
        gt_path = fetch.fetch_sample(sample.id).get(cfg.trajectory_file)
    except fetch.FetchError as e:
        return None, f"the ground-truth file is not available ({e})"
    if gt_path is None:
        return None, "the ground-truth file is not part of the sample"
    try:
        err = tum.trajectory_error(ts, np.asarray(pos), tum.load_groundtruth(gt_path))
    except (ValueError, tum.ConversionError) as e:
        return None, str(e)
    metric = data.get("frame") == "plan" or data.get("units") == "m"
    return {"ate_rmse_m": err["ate_rmse_m"], "ate_median_m": err["ate_median_m"], "ate_max_m": err["ate_max_m"],
            "scale_error_pct": err["scale_error_pct"] if metric else None, "frames": err["frames"],
            "cameras": len(data["cameras"]), "dataset": cfg.dataset, "alignment": "Sim(3) (Umeyama)",
            "trajectory_frame": data.get("frame"), "method": data.get("method"), "checked_at": _now_iso()}, ""


def _gt_reason(gt: dict[str, Any]) -> str:
    cm = gt["ate_rmse_m"] * 100
    dist = f"{cm:.1f} cm" if cm < 100 else f"{gt['ate_rmse_m']:.2f} m"
    text = f"{GT_REASON} {dist} (RMS, {gt['frames']} views) of motion-capture ground truth"
    e = gt.get("scale_error_pct")
    if e is not None:
        text += f"; real-world scale {abs(e):.0f} % too {'large' if e > 0 else 'small'}" if abs(e) >= 0.5 else \
            "; real-world scale matches"
    return text


def _gt_note(gt: dict[str, Any]) -> str:
    note = (f"Ground-truth check: the reconstructed camera positions were compared with the TUM motion capture after a "
            f"similarity alignment (Umeyama): RMS error {gt['ate_rmse_m'] * 100:.1f} cm, median "
            f"{gt['ate_median_m'] * 100:.1f} cm, worst {gt['ate_max_m'] * 100:.1f} cm over {gt['frames']} views")
    if gt.get("scale_error_pct") is not None:
        note += f"; scale error {gt['scale_error_pct']:+.1f} %"
    return note + "."


def _amend_lab(scan: Scan, reason: str | None = None, *, replace_prefix: str | None = None,
               note: tuple[str, str] | None = None) -> None:
    """Add a reason to the Lab verdict (second place, at most 8 as the pipeline keeps) and/or a note to a stage."""
    q = dict(scan.quality or {})
    lab = q.get("lab")
    if not isinstance(lab, dict):
        return
    lab = copy.deepcopy(lab)
    verdict = lab.get("verdict")
    if reason and isinstance(verdict, dict):
        prefix = replace_prefix or reason
        reasons = [r for r in verdict.get("reasons") or [] if not str(r).startswith(prefix)]
        reasons.insert(min(1, len(reasons)), reason)
        verdict["reasons"] = reasons[:8]
    if note:
        for st in lab.get("stages") or []:
            if st.get("name") == note[0]:
                notes = [n for n in st.get("notes") or [] if not str(n).startswith("Ground-truth check:")]
                st["notes"] = notes + [note[1]]
    q["lab"] = lab
    scan.quality = q


def _may_publish(db: Session, sample: Sample, twin: Twin) -> bool:
    if sample.id not in presets.PUBLISH_ONLY_IF_NONE:
        return True
    other = db.scalar(select(Twin.id).where(Twin.space_id == twin.space_id, Twin.status == "published",
                                            Twin.id != twin.id))
    return other is None


def finish_sample(sample_id: str, org_id: str, user_id: str | None, scan_id: str, *, publish: bool,
                  progress: Progress | None = None, wait: bool = True, grace_s: float = QUEUED_GRACE_S
                  ) -> dict[str, Any]:
    """After the scan was processed: the ground-truth check (video and photo samples), the method note (RGB-D) and,
    when asked, publishing the twin (detected furniture confirmed). Idempotent."""
    from ..services.twins import publish_twin

    sample = catalog.get_sample(sample_id)
    report = progress or _noop
    status = _wait_for_scan(scan_id, report, wait, grace_s)
    out: dict[str, Any] = {"sample_id": sample.id, "scan_id": scan_id, "scan_status": status}
    if status == "deferred":
        return {**out, "deferred": True}
    report(0.95, "finish", "Checking the result")
    with SessionLocal() as db:
        scan = db.get(Scan, scan_id)
        if scan is None:
            return {**out, "skipped": "the scan was deleted"}
        space = db.get(Space, scan.space_id)
        cfg = presets.GROUND_TRUTH.get(sample.id)
        if cfg is not None:
            gt, why = ground_truth_check(scan, sample, cfg)
            if gt is not None:
                scan.quality = {**(scan.quality or {}), "ground_truth": gt}
                _amend_lab(scan, _gt_reason(gt), replace_prefix=GT_REASON, note=("reconstruction", _gt_note(gt)))
                out["ground_truth"] = gt
            else:
                out["ground_truth_skipped"] = why
        if status == "review" and sample.id in presets.METHOD_NOTES:
            _amend_lab(scan, presets.METHOD_NOTES[sample.id])
            out["method_note"] = presets.METHOD_NOTES[sample.id]
        twin = db.get(Twin, scan.twin_id) if scan.twin_id else None
        published = False
        if publish and twin is not None and twin.status == "review":
            if _may_publish(db, sample, twin):
                db.commit()
                publish_twin(db, twin, user_id)
                audit(db, "twin.publish", principal=_principal(db, org_id, user_id), org_id=org_id,
                      target_type="twin", target_id=twin.id, space_id=twin.space_id,
                      details={"sample": sample.id, "objects_confirmed": "all pending"})
                published = True
            else:
                out["publish_skipped"] = "the space already has a published twin from a better capture"
        if space is not None:
            _remember(space, sample, finished_at=_now_iso(), twin_id=scan.twin_id,
                      published=bool(twin is not None and twin.status == "published"))
        lab = (scan.quality or {}).get("lab") or {}
        verdict = lab.get("verdict") if isinstance(lab, dict) else None
        db.commit()
        out.update(twin_id=scan.twin_id, published=published,
                   verdict={k: verdict.get(k) for k in ("level", "headline", "score")} if isinstance(verdict, dict)
                   else None)
    report(1.0, "finish", "Done")
    return out


# --------------------------------------------------------------------------------------------- jobs
def load_sample_job(ctx: JobContext) -> dict[str, Any]:
    """``samples.load``: payload ``{sample_id, org_id, user_id, publish}`` (+ ``step: "finish", scan_id``)."""
    p = ctx.payload
    last_stage: list[str | None] = [None]

    def progress(value: float, stage: str, message: str | None = None) -> None:
        # progress writes are throttled; stage changes and the end are always written so the UI never shows a stale
        # stage ("download" at 100 %)
        ctx.progress(value, stage, message, force=value >= 1.0 or stage != last_stage[0])
        last_stage[0] = stage

    try:
        if p.get("step") == "finish":
            deferrals = int(p.get("deferrals") or 0)
            res = finish_sample(p["sample_id"], p["org_id"], p.get("user_id"), p["scan_id"],
                                publish=bool(p.get("publish")), progress=progress,
                                grace_s=min(QUEUED_GRACE_S * (1 + deferrals), 120.0))
            if res.get("deferred"):
                if deferrals >= MAX_DEFERRALS:
                    raise SampleLoadError("the scan never started processing; is a worker for scans running?")
                with SessionLocal() as db:  # queue this step again, behind the scan it waits for
                    scan = db.get(Scan, p["scan_id"])
                    nxt = enqueue(db, SAMPLE_JOB, {**p, "deferrals": deferrals + 1}, priority=FINISH_PRIORITY,
                                  org_id=p.get("org_id"), space_id=scan.space_id if scan is not None else None)
                res["next_job_id"] = nxt.id
            return res
        return load_sample(p["sample_id"], p["org_id"], p.get("user_id"), publish=bool(p.get("publish")),
                           progress=progress)
    except fetch.FetchError as e:
        raise RetryableError(f"download failed: {e}") from e


def download_model_job(ctx: JobContext) -> dict[str, Any]:
    """``models.download``: payload ``{model_id}``. Downloads (or verifies) a model file into ``data_dir/models``,
    where the detectors and the depth model find it without a restart."""
    from ..pipeline.licenses import assert_commercial

    model_id = ctx.payload["model_id"]
    m = catalog.get_model(model_id)
    assert_commercial(model_id)
    size = m.file.size

    def on_bytes(done: int, total: int | None) -> None:
        total = total or size
        ctx.progress(done / max(total, 1), "download", f"{done / 1e6:.1f} of {total / 1e6:.1f} MB")

    ctx.progress(0.0, "download", f"Getting {m.title}", force=True)
    try:
        path = fetch.fetch_model(model_id, progress=on_bytes)
    except fetch.FetchError as e:
        raise RetryableError(f"download failed: {e}") from e
    try:
        from ..pipeline.capabilities import refresh

        refresh()  # capability flags are cached; the detectors re-discover model files on their own
    except Exception:  # noqa: BLE001 - informational only
        log.exception("could not refresh the pipeline capabilities")
    return {"model_id": m.id, "file": path.name, "bytes": path.stat().st_size, "sha256": m.file.sha256}


# --------------------------------------------------------------------------------------------- state for the API
def _job_error(job: Job) -> str | None:
    if not job.error:
        return None
    first = job.error.strip().splitlines()[0]
    for prefix in ("SampleLoadError: ", "RetryableError: ", "FetchError: "):
        first = first.removeprefix(prefix)
    return first[:300]


def _latest_jobs(db: Session, kind: str, org_id: str, key: str) -> dict[str, Job]:
    """The newest job per ``payload[key]`` (sample loads: the load step only)."""
    out: dict[str, Job] = {}
    for job in db.scalars(select(Job).where(Job.kind == kind, Job.org_id == org_id)
                          .order_by(Job.created_at.desc()).limit(500)):
        p = job.payload or {}
        if kind == SAMPLE_JOB and p.get("step", "load") != "load":
            continue
        value = p.get(key)
        if value and value not in out:
            out[value] = job
    return out


def active_job(db: Session, kind: str, org_id: str, key: str, value: str) -> Job | None:
    job = _latest_jobs(db, kind, org_id, key).get(value)
    return job if job is not None and job.status in ACTIVE else None


def sample_space(db: Session, org_id: str, sample: Sample) -> Space | None:
    return _find_space(db, org_id, sample.space_name or sample.title)


def sample_states(db: Session, org_id: str) -> list[dict[str, Any]]:
    """Every catalog sample with its state in an organisation (``GET /samples``)."""
    loaded: dict[str, tuple[Space, dict[str, Any]]] = {}
    for sp in db.scalars(select(Space).where(Space.org_id == org_id, Space.deleted_at.is_(None))
                         .order_by(Space.created_at)):
        for sid, rec in _loaded(sp).items():
            if isinstance(rec, dict):
                loaded.setdefault(sid, (sp, rec))
    jobs = _latest_jobs(db, SAMPLE_JOB, org_id, "sample_id")
    out = []
    for s in catalog.SAMPLES.values():
        files = fetch.sample_status(s.id)
        item: dict[str, Any] = {
            "id": s.id, "title": s.title, "kind": s.kind, "description": s.description, "scan_kind": s.scan_kind,
            "space_name": s.space_name, "size_mb": round(catalog.download_size(s.id) / 1e6, 1),
            "download_mb": round(files["missing_bytes"] / 1e6, 1), "licence": s.licence,
            "licence_url": s.licence_url, "attribution": s.attribution, "source_url": s.source_url,
            "recommended": s.id == RECOMMENDED,
        }
        space, rec = loaded.get(s.id, (None, {}))
        scan = db.get(Scan, rec["scan_id"]) if rec.get("scan_id") else None
        scan = scan if scan is not None and space is not None and scan.space_id == space.id else None
        cam = db.get(Camera, rec["camera_id"]) if rec.get("camera_id") else None
        cam = cam if cam is not None and space is not None and cam.space_id == space.id else None
        if space is not None:
            item["space_id"] = space.id
        if scan is not None:
            lab = (scan.quality or {}).get("lab")
            verdict = lab.get("verdict") if isinstance(lab, dict) else None
            twin = db.get(Twin, scan.twin_id) if scan.twin_id else None
            item.update(scan_id=scan.id, scan_status=scan.status, twin_id=scan.twin_id,
                        lab_verdict=verdict.get("level") if isinstance(verdict, dict) else None,
                        published=bool(twin is not None and twin.status == "published"))
        if cam is not None:
            item.update(camera_id=cam.id, camera_calibrated=bool((cam.calibration or {}).get("homography")))
        job = jobs.get(s.id)
        if job is not None:
            item["job_id"] = job.id
        if job is not None and job.status in ACTIVE:
            item.update(status="loading", progress=round(job.progress or 0.0, 3), stage=job.stage, message=job.message)
        elif job is not None and job.status == "failed":
            item.update(status="failed", error=_job_error(job))
        elif scan is not None or cam is not None:
            item["status"] = "loaded"
        else:
            item["status"] = "fetched" if files["fetched"] else "not_fetched"
        out.append(item)
    return out


def model_states(db: Session, org_id: str) -> list[dict[str, Any]]:
    """Every optional model file with whether it is installed (``GET /system/models``)."""
    jobs = _latest_jobs(db, MODEL_JOB, org_id, "model_id")
    out = []
    for m in catalog.MODELS.values():
        job = jobs.get(m.id)
        item: dict[str, Any] = {
            "id": m.id, "title": m.title, "purpose": m.purpose, "licence": m.licence, "licence_url": m.licence_url,
            "source_url": m.source_url, "attribution": m.attribution, "size_mb": m.file.size_mb,
            "optional": m.optional, "installed": fetch.model_path(m.id) is not None,
        }
        if job is not None:
            item.update(job_id=job.id, job_status=job.status)
            if job.status in ACTIVE:
                item["progress"] = round(job.progress or 0.0, 3)
            elif job.status == "failed":
                item["error"] = _job_error(job)
        out.append(item)
    return out
