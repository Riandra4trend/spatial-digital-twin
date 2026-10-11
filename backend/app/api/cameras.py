"""Cameras: CCTV/IP stream URLs, video files looped as virtual CCTV, and browser devices (laptop or phone).

A thin HTTP/WebSocket layer over ``live/streams.py`` (readers, detection, previews), ``live/urlcheck.py`` (which
URLs the server may open) and ``live/pairing.py`` (QR pairing of phones). Every endpoint needs ``camera:manage``
unless noted; preview and snapshot images are reachable only through short-lived signed URLs minted for such users.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket, WebSocketDisconnect, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import audit
from ..db import SessionLocal, get_db
from ..jobs.queue import enqueue
from ..live.homography import apply_h, fit_homography
from ..live.hub import load_live_layout
from ..live.pairing import PairingError, create_pairing_token, verify_pairing_token
from ..live.streams import (
    PREVIEW_MAX_FPS, STREAM_SOURCES, anonymize, capture_frames, downscale, encode_jpeg, iso, median_frame,
    plan_extent, probe_video_file, streams, test_source,
)
from ..live.urlcheck import (
    CameraUrlError, install_log_redaction, lan_ipv4_addresses, mask_url, validate_camera_url,
)
from ..models import Camera, CameraStream, Space
from ..schemas.api import CameraIn, CameraOut, CameraUpdate, ManualCalibrationIn
from ..schemas.cameras import CameraTestOut, LanOut, PairingOut, StillOut, StreamOut
from ..security import (
    Principal, RateLimiter, get_user, require, resolve_principal, sign_file_key, verify_file_signature,
)
from ..services.purge import purge_camera_data
from ..storage import get_storage, staging_dir
from .deps import camera_or_404, space_or_404, unprocessable

router = APIRouter(tags=["cameras"])
log = logging.getLogger("sdt.cameras")

API = "/api/v1"
VIDEO_TYPES = {"mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm", "avi": "video/x-msvideo",
               "mkv": "video/x-matroska"}
MAX_VIDEO_BYTES = 1024**3
MAX_STILL_BYTES = 20 * 1024**2
MAX_PUSH_BYTES = 2 * 1024**2
PUSH_MIN_INTERVAL_S = 1.0 / 8.0
SIGNED_TTL_S = 900          # preview/snapshot URLs
SIGN_BUCKET_S = 300         # the URL stays identical for up to 5 min, so an <img> does not reconnect on every poll
MJPEG_MAX_S = 600
MJPEG_IDLE_S = 60
COVERAGE_MAX_M = 30.0
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
capture_limiter = RateLimiter(limit=10, window_s=60)
install_log_redaction()  # WebSocket tokens, pairing tokens and preview signatures travel in query strings


# ------------------------------------------------------------------------------------------- helpers
def coverage_polygon(cam: Camera, bounds: tuple[float, float, float, float] | None = None
                     ) -> list[list[float]] | None:
    """The camera's field of view on the floor: the image from the bottom edge up to where the floor is still in
    front of the camera and within ``COVERAGE_MAX_M`` (lines map to lines, so 4 corners suffice), clipped to the
    plan's ``bounds`` when given."""
    calib = cam.calibration or {}
    H = calib.get("homography")
    size = calib.get("image_size") or cam.image_size
    if H is None or not size:
        return None
    w, h = float(size[0]), float(size[1])
    Hm = np.asarray(H, np.float64)

    def denom(u: float, v: float) -> float:
        return float(Hm[2, 0] * u + Hm[2, 1] * v + Hm[2, 2])

    sign = np.sign(denom(w / 2, h))
    if sign == 0 or not np.isfinite(Hm).all():
        return None
    base = apply_h(Hm, [(w / 2, h)])[0]
    top = h
    for v in np.linspace(h, 0.0, 65)[1:]:
        if any(np.sign(denom(u, v)) != sign or abs(denom(u, v)) < 1e-9 for u in (0.0, w)):
            break
        pts = apply_h(Hm, [(0.0, v), (w, v)])
        if not np.isfinite(pts).all() or float(np.max(np.linalg.norm(pts - base, axis=1))) > COVERAGE_MAX_M:
            break
        top = float(v)
    if top >= h:
        return None
    corners = apply_h(Hm, [(0, h), (w, h), (w, top), (0, top)])
    if bounds is not None:
        from shapely.geometry import Polygon, box

        poly = Polygon(corners)
        if not poly.is_valid:
            poly = poly.buffer(0)
        poly = poly.intersection(box(*bounds))
        if poly.is_empty:
            return None
        if poly.geom_type != "Polygon":  # several pieces: keep the largest
            poly = max(getattr(poly, "geoms", [poly]), key=lambda g: g.area)
            if poly.geom_type != "Polygon":
                return None
        corners = list(poly.exterior.coords)[:-1]
    return [[round(float(x), 3), round(float(y), 3)] for x, y in corners]


def plan_bounds(space_id: str) -> tuple[float, float, float, float] | None:
    """Extent of the space's published plan (coverage polygons are clipped to it)."""
    layout = load_live_layout(space_id)
    return plan_extent(layout) if layout is not None else None


def camera_out(cam: Camera, row: CameraStream | None, bounds: tuple[float, float, float, float] | None | object = ...
               ) -> dict[str, Any]:
    if bounds is ...:
        bounds = plan_bounds(cam.space_id) if (cam.calibration or {}).get("homography") else None
    return {
        "id": cam.id, "space_id": cam.space_id, "name": cam.name, "source": cam.source,
        "external_id": cam.external_id, "level_id": cam.level_id, "image_size": cam.image_size,
        "calibration": cam.calibration, "status": cam.status, "created_at": cam.created_at,
        "url_masked": mask_url(cam.rtsp_url) if cam.source == "rtsp" else None,
        "coverage": coverage_polygon(cam, bounds), "stream": streams.describe(cam, row),  # type: ignore[arg-type]
    }


def _row(db: Session, cam: Camera, create: bool = False) -> CameraStream | None:
    row = db.get(CameraStream, cam.id)
    if row is None and create:
        row = CameraStream(camera_id=cam.id, enabled=False, settings={})
        db.add(row)
        db.flush()
    return row


def _stream_camera(db: Session, p: Principal, camera_id: str) -> Camera:
    cam = camera_or_404(db, p, camera_id)
    if cam.source not in STREAM_SOURCES:
        raise unprocessable("PRD 1 cameras are fed by PRD 1; they have no server-side stream", code="wrong_source")
    return cam


def _check_privacy(space: Space, settings: Any) -> None:
    if settings is not None and settings.privacy_blur is False and space.is_private_home:
        raise unprocessable("previews of a private home are always blurred", code="privacy_required")


def _rate_limit(p: Principal, what: str) -> None:
    if not capture_limiter.hit(f"{p.id}:{what}"):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many camera captures; wait a minute")


def _source_of(db: Session, cam: Camera) -> tuple[str, bool]:
    """(validated URL, False) for network cameras, (local path, True) for video-file cameras."""
    if cam.source == "rtsp":
        try:
            return validate_camera_url(cam.rtsp_url or ""), False
        except CameraUrlError as e:
            raise unprocessable(str(e), code="camera_url_invalid") from None
    if cam.source == "file":
        row = _row(db, cam)
        if row is None or not row.file_key:
            raise unprocessable("upload a video for this camera first", code="no_video")
        try:
            return str(get_storage().local_path(row.file_key)), True
        except FileNotFoundError:
            raise unprocessable("the uploaded video is missing; upload it again", code="no_video") from None
    raise unprocessable("this camera has no stream the server can open", code="wrong_source")


def _signed_query(camera_id: str) -> str:
    now = int(time.time())
    exp, sig = sign_file_key(f"cam/{camera_id}", ttl_s=SIGNED_TTL_S - now % SIGN_BUCKET_S)
    return f"exp={exp}&sig={sig}"


def _check_signature(camera_id: str, exp: int, sig: str) -> None:
    if not verify_file_signature(f"cam/{camera_id}", exp, sig):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "link expired or invalid")


def _still_key(camera_id: str) -> str:
    return f"cameras/{camera_id}/still.jpg"


def _still_out(camera_id: str) -> dict[str, Any] | None:
    from PIL import Image

    key = _still_key(camera_id)
    store = get_storage()
    if not store.exists(key):
        return None
    with store.open(key) as f, Image.open(f) as im:
        w, h = im.size
    exp, sig = sign_file_key(key)
    return {"url": f"{API}/files/{key}?exp={exp}&sig={sig}", "width": w, "height": h}


def _still_jpeg(img: np.ndarray) -> tuple[bytes, int, int]:
    """People-safe JPEG of a calibration still: heads of detected people and faces blurred, EXIF dropped."""
    det = streams.detector()
    boxes = None
    if det is not None:
        try:
            boxes = det.detect(img, conf=0.3)
        except Exception as e:  # pragma: no cover - defensive
            log.warning("detection on a still failed: %s", e)
    safe, _ = anonymize(img, boxes)
    h, w = safe.shape[:2]
    return encode_jpeg(safe, 90), w, h


def _store_still(db: Session, cam: Camera, data: bytes, w: int, h: int) -> dict[str, Any]:
    get_storage().put_bytes(_still_key(cam.id), data, "image/jpeg")
    cam.image_size = [w, h]
    db.commit()
    out = _still_out(cam.id)
    assert out is not None
    return out


async def _read_form_file(request: Request, limit: int) -> tuple[str, Any]:
    """The multipart field ``file`` (filename, starlette UploadFile); refuses bodies over ``limit`` up front."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > limit + 1024**2:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"the file is larger than {limit // 1024**2} MB")
    form = await request.form(max_files=1, max_fields=8)
    upload = form.get("file")
    if upload is None or isinstance(upload, str):
        await form.close()
        raise unprocessable("send the file as the multipart field 'file'")
    return upload.filename or "", (form, upload)


def _copy_limited(src: BinaryIO, dst: Path, limit: int) -> int | None:
    """Copy ``src`` to ``dst``; None (and no file) when it is larger than ``limit`` bytes."""
    size = 0
    with open(dst, "wb") as out:
        while chunk := src.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                break
            out.write(chunk)
    if size > limit:
        dst.unlink(missing_ok=True)
        return None
    return size


# ------------------------------------------------------------------------------------------- CRUD
@router.get("/spaces/{space_id}/cameras", response_model=list[CameraOut])
def list_cameras(space_id: str, p: Principal = Depends(require("live:view")), db: Session = Depends(get_db)):
    space_or_404(db, p, space_id)
    cams = list(db.scalars(select(Camera).where(Camera.space_id == space_id).order_by(Camera.created_at)))
    rows = {r.camera_id: r for r in db.scalars(select(CameraStream).where(
        CameraStream.camera_id.in_([c.id for c in cams])))} if cams else {}
    bounds = plan_bounds(space_id) if any((c.calibration or {}).get("homography") for c in cams) else None
    return [camera_out(c, rows.get(c.id), bounds) for c in cams]


@router.post("/spaces/{space_id}/cameras", response_model=CameraOut, status_code=201)
def create_camera(space_id: str, body: CameraIn, request: Request, p: Principal = Depends(require("camera:manage")),
                  db: Session = Depends(get_db)):
    _check_privacy(space_or_404(db, p, space_id), body.settings)
    url = None
    if body.source == "rtsp":
        if not body.rtsp_url:
            raise unprocessable("CCTV/IP cameras need a stream URL (rtsp://, rtsps://, http:// or https://)",
                                code="camera_url_invalid")
        try:
            url = validate_camera_url(body.rtsp_url)
        except CameraUrlError as e:
            raise unprocessable(str(e), code="camera_url_invalid") from None
    elif body.rtsp_url:
        raise unprocessable("only CCTV/IP cameras (source rtsp) take a stream URL", code="wrong_source")
    if body.settings is not None and body.source not in STREAM_SOURCES:
        raise unprocessable("PRD 1 cameras have no stream settings", code="wrong_source")
    cam = Camera(space_id=space_id, name=body.name, source=body.source, external_id=body.external_id, rtsp_url=url,
                 level_id=body.level_id, image_size=list(body.image_size) if body.image_size else None)
    db.add(cam)
    db.flush()
    row = None
    if body.source in STREAM_SOURCES:
        raw = body.settings.model_dump(exclude_none=True) if body.settings else {}
        row = CameraStream(camera_id=cam.id, enabled=True, settings=raw)
        db.add(row)
    db.commit()
    audit(db, "camera.create", principal=p, request=request, target_type="camera", target_id=cam.id,
          space_id=space_id, details={"source": cam.source, "url": mask_url(url)})
    streams.reconcile(cam.id)
    return camera_out(cam, row)


@router.get("/cameras/{camera_id}", response_model=CameraOut)
def get_camera(camera_id: str, p: Principal = Depends(require("live:view")), db: Session = Depends(get_db)):
    cam = camera_or_404(db, p, camera_id)
    return camera_out(cam, _row(db, cam))


@router.patch("/cameras/{camera_id}", response_model=CameraOut)
def update_camera(camera_id: str, body: CameraUpdate, request: Request,
                  p: Principal = Depends(require("camera:manage")), db: Session = Depends(get_db)):
    cam = camera_or_404(db, p, camera_id)
    fields = body.model_fields_set
    changed: list[str] = []
    if "rtsp_url" in fields:
        if cam.source != "rtsp":
            raise unprocessable("only CCTV/IP cameras (source rtsp) have a stream URL", code="wrong_source")
        if not body.rtsp_url:
            raise unprocessable("enter the camera's stream URL", code="camera_url_invalid")
        try:
            cam.rtsp_url = validate_camera_url(body.rtsp_url)
        except CameraUrlError as e:
            raise unprocessable(str(e), code="camera_url_invalid") from None
        changed.append("rtsp_url")
    for key in ("name", "level_id"):
        if key in fields:
            value = getattr(body, key)
            if not value:
                raise unprocessable(f"{key} cannot be empty")
            setattr(cam, key, value)
            changed.append(key)
    if "external_id" in fields:
        cam.external_id = body.external_id
        changed.append("external_id")
    if "image_size" in fields:
        cam.image_size = list(body.image_size) if body.image_size else None
        changed.append("image_size")
    row = _row(db, cam)
    if "settings" in fields:
        if cam.source not in STREAM_SOURCES:
            raise unprocessable("PRD 1 cameras have no stream settings", code="wrong_source")
        _check_privacy(db.get(Space, cam.space_id), body.settings)
        row = _row(db, cam, create=True)
        patch = body.settings.model_dump(exclude_unset=True) if body.settings else {}
        merged = {**(row.settings or {}), **patch}
        row.settings = {k: v for k, v in merged.items() if v is not None}  # null resets a setting to its default
        changed.append("settings")
    db.commit()
    audit(db, "camera.update", principal=p, request=request, target_type="camera", target_id=cam.id,
          space_id=cam.space_id, details={"fields": changed})
    streams.reconcile(cam.id)
    return camera_out(cam, row)


@router.delete("/cameras/{camera_id}", status_code=204)
def delete_camera(camera_id: str, request: Request, p: Principal = Depends(require("camera:manage")),
                  db: Session = Depends(get_db)):
    cam = camera_or_404(db, p, camera_id)
    space_id, details = cam.space_id, {"name": cam.name, "source": cam.source}
    db.delete(cam)  # camera_streams cascades
    db.commit()
    with streams.hold(camera_id):  # the reader must let go of the video before it is deleted
        try:
            purge_camera_data(camera_id)
        except OSError as e:  # pragma: no cover - leftovers are harmless; keys are unguessable
            log.warning("could not delete the files of camera %s: %s", camera_id, e)
    streams.reconcile(camera_id)
    audit(db, "camera.delete", principal=p, request=request, target_type="camera", target_id=camera_id,
          space_id=space_id, details=details)


# ------------------------------------------------------------------------------------------- video file cameras
@router.post("/cameras/{camera_id}/video", response_model=CameraOut)
async def upload_video(camera_id: str, request: Request, p: Principal = Depends(require("camera:manage")),
                       db: Session = Depends(get_db)):
    """A video looped as a virtual CCTV camera (multipart field ``file``: mp4, mov, webm, avi or mkv, ≤ 1 GiB)."""
    cam = camera_or_404(db, p, camera_id)
    if cam.source != "file":
        raise unprocessable("only video-file cameras take an uploaded video", code="wrong_source")
    filename, (form, upload) = await _read_form_file(request, MAX_VIDEO_BYTES)
    try:
        ext = Path(filename).suffix.lower().lstrip(".")
        if ext not in VIDEO_TYPES:
            raise unprocessable("upload an MP4, MOV, WebM, AVI or MKV video", code="video_unsupported")
        staged = staging_dir("cameras", cam.id) / f"upload.{ext}"
        size = await asyncio.to_thread(_copy_limited, upload.file, staged, MAX_VIDEO_BYTES)
    finally:
        await form.close()
    if size is None:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "videos are limited to 1 GiB")
    try:
        info = await asyncio.to_thread(probe_video_file, str(staged))
    except ValueError as e:
        staged.unlink(missing_ok=True)
        raise unprocessable(str(e), code="video_unreadable") from None
    key = f"cameras/{cam.id}/loop.{ext}"

    def install() -> None:
        store = get_storage()
        with streams.hold(cam.id):  # Windows cannot replace a file the reader has open
            for other in VIDEO_TYPES:
                if other != ext:
                    store.delete(f"cameras/{cam.id}/loop.{other}")
            store.put_file(key, staged, VIDEO_TYPES[ext], move=True)

    try:
        await asyncio.to_thread(install)
    except OSError as e:
        staged.unlink(missing_ok=True)
        log.warning("could not store the video of camera %s: %s", cam.id, e)
        raise HTTPException(status.HTTP_409_CONFLICT, {"message": "the old video is still in use; try again"}) from None
    shutil.rmtree(staged.parent, ignore_errors=True)
    row = _row(db, cam, create=True)
    row.file_key = key
    row.last_error = None
    if not cam.image_size:
        cam.image_size = [info["width"], info["height"]]
    db.commit()
    audit(db, "camera.update", principal=p, request=request, target_type="camera", target_id=cam.id,
          space_id=cam.space_id, details={"video": {"bytes": size, "format": ext, **info}})
    await asyncio.to_thread(streams.reconcile, cam.id)
    return camera_out(cam, row)


# ------------------------------------------------------------------------------------------- testing & streaming
@router.post("/cameras/{camera_id}/test", response_model=CameraTestOut)
def test_camera(camera_id: str, p: Principal = Depends(require("camera:manage")), db: Session = Depends(get_db)):
    """Open the URL or video once (6 s timeouts) and return a blurred snapshot."""
    cam = camera_or_404(db, p, camera_id)
    if cam.source not in ("rtsp", "file"):
        raise unprocessable("only CCTV/IP and video-file cameras can be tested from the server", code="wrong_source")
    _rate_limit(p, "test")
    source, is_file = _source_of(db, cam)
    db.close()  # do not hold a connection during a slow network open
    return test_source(source, is_file, streams.detector())


def _set_enabled(db: Session, cam: Camera, enabled: bool, request: Request, p: Principal) -> dict[str, Any]:
    row = _row(db, cam, create=True)
    row.enabled = enabled
    if enabled:
        row.last_error = None
    db.commit()
    audit(db, "camera.stream_start" if enabled else "camera.stream_stop", principal=p, request=request,
          target_type="camera", target_id=cam.id, space_id=cam.space_id)
    streams.reconcile(cam.id)
    return camera_out(cam, row)


@router.post("/cameras/{camera_id}/stream/start", response_model=CameraOut)
def start_stream(camera_id: str, request: Request, p: Principal = Depends(require("camera:manage")),
                 db: Session = Depends(get_db)):
    return _set_enabled(db, _stream_camera(db, p, camera_id), True, request, p)


@router.post("/cameras/{camera_id}/stream/stop", response_model=CameraOut)
def stop_stream(camera_id: str, request: Request, p: Principal = Depends(require("camera:manage")),
                db: Session = Depends(get_db)):
    return _set_enabled(db, _stream_camera(db, p, camera_id), False, request, p)


@router.get("/cameras/{camera_id}/stream", response_model=StreamOut)
def stream_status(camera_id: str, p: Principal = Depends(require("camera:manage")), db: Session = Depends(get_db)):
    """Live status plus signed, relative preview (MJPEG) and snapshot URLs (valid ≥ 10 min)."""
    cam = _stream_camera(db, p, camera_id)
    streams.want_preview(cam.id)  # the Cameras page polls this while it shows the camera: keep previews fresh
    q = _signed_query(cam.id)
    return {**(streams.describe(cam, _row(db, cam)) or {}), "camera_id": cam.id,
            "preview_url": f"{API}/cameras/{cam.id}/preview.mjpg?{q}",
            "snapshot_url": f"{API}/cameras/{cam.id}/snapshot.jpg?{q}"}


def _camera_exists(camera_id: str) -> bool:
    with SessionLocal() as db:
        return db.get(Camera, camera_id) is not None


@router.get("/cameras/{camera_id}/preview.mjpg")
async def preview_mjpeg(camera_id: str, exp: int, sig: str, frames: int | None = None):
    """``multipart/x-mixed-replace`` stream of the newest annotated, blurred previews (≤ 8 fps; ends after 10 min,
    after a minute without new frames, or after ``frames`` frames). Authorised by the signature only."""
    _check_signature(camera_id, exp, sig)
    if not await asyncio.to_thread(_camera_exists, camera_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "camera not found")
    limit = frames if frames and frames > 0 else None

    async def parts():
        loop = asyncio.get_running_loop()
        started = last_new = loop.time()
        last_seq = None
        sent = 0
        while loop.time() - started < MJPEG_MAX_S:
            streams.want_preview(camera_id)
            pv = streams.latest_preview(camera_id)
            now = loop.time()
            if pv is not None and pv.seq != last_seq:
                last_seq, last_new = pv.seq, now
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(pv.jpeg)).encode()
                       + b"\r\n\r\n" + pv.jpeg + b"\r\n")
                sent += 1
                if limit is not None and sent >= limit:
                    return
            elif now - last_new > MJPEG_IDLE_S:
                return
            await asyncio.sleep(1.0 / PREVIEW_MAX_FPS)

    return StreamingResponse(parts(), media_type="multipart/x-mixed-replace; boundary=frame",
                             headers={"Content-Encoding": "identity", "X-Accel-Buffering": "no", **NO_STORE})


@router.get("/cameras/{camera_id}/snapshot.jpg")
def snapshot(camera_id: str, exp: int, sig: str):
    """Newest annotated preview; the calibration still when the camera is not streaming. Signature only."""
    _check_signature(camera_id, exp, sig)
    streams.want_preview(camera_id)
    pv = streams.latest_preview(camera_id)
    if pv is not None:
        return Response(pv.jpeg, media_type="image/jpeg", headers=NO_STORE)
    store = get_storage()
    key = _still_key(camera_id)
    if store.exists(key):
        return Response(store.get_bytes(key), media_type="image/jpeg", headers=NO_STORE)
    raise HTTPException(status.HTTP_404_NOT_FOUND, "no image from this camera yet")


# ------------------------------------------------------------------------------------------- calibration stills
@router.post("/cameras/{camera_id}/still", response_model=StillOut)
def capture_still(camera_id: str, p: Principal = Depends(require("camera:manage")), db: Session = Depends(get_db)):
    """A people-free still for calibration: the per-pixel median of ~15 frames over ≤ 8 s (blurred, stored)."""
    cam = camera_or_404(db, p, camera_id)
    if cam.source == "browser":
        raise unprocessable("browser cameras cannot be captured from the server; upload a still instead",
                            code="wrong_source")
    if cam.source not in ("rtsp", "file"):
        raise unprocessable("upload a still image for PRD 1 cameras", code="wrong_source")
    _rate_limit(p, "still")
    frames = streams.recent_frames(cam.id, n=15, max_s=8.0)
    if not frames or len(frames) < 5:
        source, is_file = _source_of(db, cam)
        try:
            frames = capture_frames(source, is_file, n=15, max_s=8.0)
        except ValueError as e:
            raise unprocessable(str(e), code="camera_unreachable") from None
    data, w, h = _still_jpeg(median_frame(frames))
    out = _store_still(db, cam, data, w, h)
    audit(db, "camera.update", principal=p, target_type="camera", target_id=cam.id, space_id=cam.space_id,
          details={"still": "captured", "frames": len(frames)})
    return out


@router.post("/cameras/{camera_id}/still/upload", response_model=StillOut)
async def upload_still(camera_id: str, request: Request, p: Principal = Depends(require("camera:manage")),
                       db: Session = Depends(get_db)):
    """Upload a still (JPEG/PNG/WebP, ≤ 20 MB) to click calibration points on; blurred and re-encoded."""
    import cv2

    cam = camera_or_404(db, p, camera_id)
    _, (form, upload) = await _read_form_file(request, MAX_STILL_BYTES)
    try:
        data = await upload.read(MAX_STILL_BYTES + 1)
    finally:
        await form.close()
    if len(data) > MAX_STILL_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "stills are limited to 20 MB")

    def prepare() -> tuple[bytes, int, int] | None:
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)  # applies EXIF orientation
        if img is None:
            return None
        img, _ = downscale(img, 4096)
        return _still_jpeg(img)

    prepared = await asyncio.to_thread(prepare)
    if prepared is None:
        raise unprocessable("the image could not be read (use JPEG, PNG or WebP)", code="image_unreadable")
    out = _store_still(db, cam, *prepared)
    audit(db, "camera.update", principal=p, request=request, target_type="camera", target_id=cam.id,
          space_id=cam.space_id, details={"still": "uploaded"})
    return out


@router.get("/cameras/{camera_id}/still", response_model=StillOut)
def get_still(camera_id: str, p: Principal = Depends(require("camera:manage")), db: Session = Depends(get_db)):
    cam = camera_or_404(db, p, camera_id)
    out = _still_out(cam.id)
    if out is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no still for this camera yet")
    return out


# ------------------------------------------------------------------------------------------- calibration
@router.post("/cameras/{camera_id}/calibrate/manual", response_model=CameraOut)
def calibrate_manual(camera_id: str, body: ManualCalibrationIn, request: Request,
                     p: Principal = Depends(require("camera:manage")), db: Session = Depends(get_db)):
    """Click ≥ 4 floor points in the camera image and the same points on the plan."""
    cam = camera_or_404(db, p, camera_id)
    try:
        fit = fit_homography(body.image_points, body.floor_points)
    except ValueError as e:
        raise unprocessable(str(e)) from None
    size = list(body.image_size) if body.image_size else (list(cam.image_size) if cam.image_size else None)
    cam.calibration = {**fit, "method": "manual", "image_points": [list(pt) for pt in body.image_points],
                       "floor_points": [list(pt) for pt in body.floor_points],
                       "calibrated_at": datetime.now(timezone.utc).isoformat(), "image_size": size}
    if body.image_size:
        cam.image_size = list(body.image_size)
    cam.status = "calibrated" if fit["quality"] != "poor" else "calibration_poor"
    db.commit()
    audit(db, "camera.calibrate", principal=p, request=request, target_type="camera", target_id=cam.id,
          space_id=cam.space_id, details={"method": "manual", "quality": fit["quality"],
                                          "rms_error_m": round(fit["rms_error_m"], 3), "points": fit["points"]})
    streams.reconcile(cam.id)
    return camera_out(cam, _row(db, cam))


@router.post("/cameras/{camera_id}/calibrate/auto", status_code=202)
def calibrate_auto(camera_id: str, request: Request, p: Principal = Depends(require("camera:manage")),
                   db: Session = Depends(get_db)) -> dict:
    """CCTV auto-import (DT-FR-06): camera pose and floor plane from frames of the stream or the video file.
    The job targets exactly this camera; a request body is ignored."""
    cam = camera_or_404(db, p, camera_id)
    if cam.source not in ("rtsp", "file"):
        raise unprocessable("automatic calibration needs a CCTV/IP stream or a video file; calibrate this camera with "
                            "4 points instead", code="wrong_source")
    _source_of(db, cam)  # validates the URL / checks that a video was uploaded
    job = enqueue(db, "camera.autocalibrate", {"camera_id": cam.id}, org_id=p.org_id, space_id=cam.space_id)
    cam.status = "calibrating"
    db.commit()
    audit(db, "camera.calibrate", principal=p, request=request, target_type="camera", target_id=cam.id,
          space_id=cam.space_id, details={"method": "auto", "job_id": job.id})
    return {"job_id": job.id}


@router.get("/cameras/{camera_id}/floor-polygon")
def camera_coverage(camera_id: str, p: Principal = Depends(require("live:view")), db: Session = Depends(get_db)) -> dict:
    """The camera's field of view projected on the floor (drawn on the plan)."""
    cam = camera_or_404(db, p, camera_id)
    return {"polygon": coverage_polygon(cam, plan_bounds(cam.space_id))}


# ------------------------------------------------------------------------------------------- browser devices
@router.post("/cameras/{camera_id}/pairing", response_model=PairingOut)
def create_pairing(camera_id: str, request: Request, p: Principal = Depends(require("camera:manage")),
                   db: Session = Depends(get_db)):
    """A 12-hour token that lets a phone push frames for this browser camera without signing in (QR code)."""
    cam = camera_or_404(db, p, camera_id)
    if cam.source != "browser":
        raise unprocessable("only browser cameras can be paired with a phone", code="wrong_source")
    token, exp = create_pairing_token(cam.id, p.org_id)
    audit(db, "camera.pairing", principal=p, request=request, target_type="camera", target_id=cam.id,
          space_id=cam.space_id, details={"expires_at": iso(exp)})
    return {"token": token, "path": f"/device/{cam.id}?pair={token}", "expires_at": iso(exp)}


class _PushRefused(Exception):
    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code, self.reason = code, reason


def _authorize_push(ws: WebSocket, camera_id: str) -> None:
    """A signed-in ``camera:manage`` user (``?token=``) or a pairing token (``?pair=``) for this camera."""
    with SessionLocal() as db:
        pair = ws.query_params.get("pair")
        if pair:
            try:
                claims = verify_pairing_token(pair, camera_id)
            except PairingError as e:
                raise _PushRefused(4401, str(e)) from None
            cam = db.get(Camera, camera_id)
            space = db.get(Space, cam.space_id) if cam is not None else None
            if cam is None or space is None or space.deleted_at is not None or space.org_id != claims.org_id:
                raise _PushRefused(4404, "camera not found")
        else:
            try:
                p = resolve_principal(ws, db, ws.query_params.get("token"))  # type: ignore[arg-type]
            except HTTPException as e:
                raise _PushRefused(4401, str(e.detail)) from None
            if not p.can("camera:manage"):
                raise _PushRefused(4403, "missing permission: camera:manage")
            try:
                cam = camera_or_404(db, p, camera_id)
            except HTTPException:
                raise _PushRefused(4404, "camera not found") from None
        if cam.source != "browser":
            raise _PushRefused(4403, "this camera does not take frames from a browser")
        row = db.get(CameraStream, cam.id)
        if row is None or not row.enabled:
            raise _PushRefused(4409, "this camera is stopped; start it on the Cameras page")


@router.websocket("/cameras/{camera_id}/push")
async def push_frames(ws: WebSocket, camera_id: str) -> None:
    """A browser device streams binary JPEG frames (≤ 2 MB, ≤ 8 fps; older unprocessed frames are dropped) and gets
    one ``result`` per processed frame: boxes, ids and floor positions. Close codes: 4401 bad token, 4403 not allowed,
    4404 unknown camera, 4409 camera stopped or taken over by another device."""
    await ws.accept()
    try:
        await asyncio.to_thread(_authorize_push, ws, camera_id)
        session = await asyncio.to_thread(streams.open_push, camera_id)
    except _PushRefused as e:
        await ws.close(code=e.code, reason=e.reason[:120])
        return
    except LookupError:
        await ws.close(code=4404, reason="camera not found")
        return
    loop = asyncio.get_running_loop()
    send_lock = asyncio.Lock()
    pending: list[tuple[int, bytes, float] | None] = [None]
    ready = asyncio.Event()
    closed = asyncio.Event()
    numbers = itertools.count(1)

    async def send(msg: dict) -> None:
        async with send_lock:
            await ws.send_json(msg)

    async def receive() -> None:
        try:
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    return
                data = msg.get("bytes")
                if data is not None:
                    seq = next(numbers)
                    if len(data) > MAX_PUSH_BYTES:
                        await send({"type": "error", "message": f"frame {seq} is larger than 2 MB; lower the "
                                                                "resolution or the JPEG quality"})
                        continue
                    pending[0] = (seq, data, time.time())  # replaces an older frame not processed yet
                    ready.set()
                elif msg.get("text"):
                    try:
                        hello = json.loads(msg["text"])
                    except ValueError:
                        continue
                    if isinstance(hello, dict) and hello.get("type") == "hello":
                        session.hello(hello.get("device"), hello.get("facing"))
        except (WebSocketDisconnect, RuntimeError):
            return
        finally:
            closed.set()
            ready.set()

    reader = asyncio.create_task(receive())
    last = 0.0
    try:
        while not closed.is_set() and session.stop_reason is None:
            try:
                await asyncio.wait_for(ready.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            ready.clear()
            item, pending[0] = pending[0], None
            if item is None or closed.is_set() or session.stop_reason is not None:
                continue
            wait = last + PUSH_MIN_INTERVAL_S - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
                if pending[0] is not None:  # a newer frame arrived meanwhile: process that one
                    item, pending[0] = pending[0], None
            last = time.monotonic()
            seq, data, t_recv = item
            result = await loop.run_in_executor(streams.executor(), session.process_jpeg, data, t_recv)
            if closed.is_set():
                break
            if isinstance(result, str):
                await send({"type": "error", "message": result})
            else:
                await send({**result.message(), "seq": seq})
        if session.stop_reason is not None and not closed.is_set():
            await send({"type": "error", "message": session.stop_reason})
            await ws.close(code=4409, reason=session.stop_reason[:120])
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        reader.cancel()
        streams.close_push(session)


# ------------------------------------------------------------------------------------------- LAN hints for phones
@router.get("/system/lan", response_model=LanOut, tags=["admin"])
def system_lan(request: Request, p: Principal = Depends(get_user)) -> dict:
    """This machine's LAN addresses, so a phone on the same Wi-Fi can open the app (no external calls)."""
    server = request.scope.get("server") or (None, None)
    port = request.url.port or server[1]
    return {"hosts": lan_ipv4_addresses(), "api_port": port,
            "https_hint": "Phones only allow camera access on HTTPS pages. Serve the web app on your network over "
                          "HTTPS (for development: npm run dev -- --host with the basic-ssl plugin), open "
                          "https://<one of these addresses>:<web app port> on the phone, accept the self-signed "
                          "certificate once, and keep the phone on the same Wi-Fi as this computer."}
