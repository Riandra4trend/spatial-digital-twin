"""CCTV auto-import (DT-FR-06): camera pose and floor plane from frames of an empty period, replacing manual
4-point calibration.

1. Frames from the stream (or the looped video file) over a short period; a per-pixel temporal median removes
   passers-by (no detector needed). Network sources are opened with timeouts and re-validated first.
2. Monocular metric depth (MapAnything / Depth Anything 3 on a GPU worker, else Depth Anything V2 metric-indoor on
   the CPU via ``app.vision.mono_depth``) gives a point cloud in the camera frame.
3. RANSAC finds the floor plane → camera height, pitch and roll.
4. Wall points projected onto the floor are registered against the twin's walls (yaw search + FFT translation),
   giving the camera's pose in the twin and the image → floor homography (in the camera's own pixels).

Any failure leaves the camera usable: the previous calibration (if any) stays active, otherwise the status becomes
``calibration_failed``; it never stays ``calibrating``.
"""
from __future__ import annotations

import logging
import math
from typing import Any

import numpy as np

from ..db import SessionLocal
from ..jobs.queue import JobContext
from ..models import Camera, CameraStream
from ..pipeline.bundle import PipelineError
from ..pipeline.geometry3d import ransac_plane, rotation_between
from .homography import homography_from_pose
from .hub import load_live_layout

log = logging.getLogger("sdt.cctv")

DEFAULT_HFOV_DEG = 60.0  # typical CCTV lens when the depth model does not estimate intrinsics


def background_frame(url: str, frames: int = 30, every_s: float = 0.5, *, is_file: bool = False) -> np.ndarray:
    """Median of ``frames`` frames over ``frames × every_s`` seconds of a stream (or spread over a video file)."""
    from .streams import capture_frames, median_frame
    from .urlcheck import CameraUrlError, validate_camera_url

    if not is_file:
        try:
            url = validate_camera_url(url)
        except CameraUrlError as e:
            raise PipelineError(f"the camera URL cannot be used: {e}", "Fix the stream URL on the Cameras page.") from None
    try:
        stack = capture_frames(url, is_file, n=frames, max_s=frames * every_s)
    except ValueError as e:
        raise PipelineError(f"could not read the camera: {e}", "Check the stream URL and that this server can "
                            "reach the camera, or upload the video again.") from None
    if len(stack) < 5:
        raise PipelineError("the camera stream returned too few frames")
    return median_frame(stack)


def intrinsics_from_hfov(w: int, h: int, hfov_deg: float = DEFAULT_HFOV_DEG) -> np.ndarray:
    f = (w / 2.0) / math.tan(math.radians(hfov_deg) / 2.0)
    return np.array([[f, 0.0, w / 2.0], [0.0, f, h / 2.0], [0.0, 0.0, 1.0]])


NO_DEPTH_MODEL = ("automatic calibration needs a monocular depth model, and none is installed",
                  "Install the Depth Anything V2 model (Admin › Engine room) or calibrate with 4 points instead.")


def _cpu_depth_model():
    try:  # Depth Anything V2 metric-indoor small (ONNX), written by the pipeline team
        from ..vision.mono_depth import get_mono_depth
    except ImportError:
        return None
    return get_mono_depth()


def depth_available() -> bool:
    """Whether any monocular metric depth backend can run here (checked before grabbing frames)."""
    from ..pipeline.capabilities import capabilities

    caps = capabilities()
    return bool(caps.get("mapanything") or caps.get("depth_anything")) or _cpu_depth_model() is not None


def monocular_depth(img: np.ndarray) -> tuple[np.ndarray, np.ndarray]:  # pragma: no cover - needs a depth model
    """Metric depth + intrinsics for one image."""
    from ..pipeline.capabilities import capabilities

    caps = capabilities()
    if caps["mapanything"]:
        import torch
        from mapanything.utils.image import preprocess_inputs

        from ..pipeline.reconstruction.mapanything import _load

        model = _load()
        views = preprocess_inputs([{"img": img[:, :, ::-1].copy()}])
        with torch.no_grad():
            pred = model.infer(views, use_amp=True, amp_dtype="bf16")[0]
        return pred["depth_z"][0, ..., 0].float().cpu().numpy(), pred["intrinsics"][0].float().cpu().numpy()
    if caps["depth_anything"]:
        from depth_anything_3.api import DepthAnything3

        model = DepthAnything3.from_pretrained("depth-anything/DA3METRIC-LARGE")
        out = model.inference([img[:, :, ::-1]])
        return np.asarray(out.depth[0], np.float32), np.asarray(out.intrinsics[0], np.float32)
    model = _cpu_depth_model()  # CPU fallback
    if model is not None:
        depth = np.asarray(model.predict(img), np.float32)
        h, w = depth.shape[:2]
        return depth, intrinsics_from_hfov(w, h)
    raise PipelineError(*NO_DEPTH_MODEL)


def wall_raster(layout, cell: float = 0.1) -> tuple[np.ndarray, np.ndarray]:
    from ..geometry.shapes import plan_geometry

    geo = plan_geometry(layout)
    minx, miny, maxx, maxy = geo.walls_solid.bounds
    lo = np.array([minx - 2, miny - 2])
    shape = (int((maxy - miny + 4) / cell) + 1, int((maxx - minx + 4) / cell) + 1)
    import shapely

    ys, xs = np.mgrid[0:shape[0], 0:shape[1]]
    pts_x, pts_y = lo[0] + (xs.ravel() + 0.5) * cell, lo[1] + (ys.ravel() + 0.5) * cell
    inside = shapely.contains_xy(geo.walls_solid.buffer(0.1), pts_x, pts_y).reshape(shape)
    return inside.astype(np.float32), lo


def register_2d(cam_xy: np.ndarray, target: np.ndarray, lo: np.ndarray, cell: float = 0.1) -> tuple[float, float, float, float]:
    """Best (yaw, tx, ty, score) placing camera-frame floor points onto the target wall raster."""
    best = (0.0, 0.0, 0.0, -1.0)
    F = np.fft.rfft2(target)
    for deg in range(0, 360, 1):
        a = math.radians(deg)
        R = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
        pts = cam_xy @ R.T
        src = np.zeros_like(target)
        ij = np.floor((pts - pts.min(0)) / cell).astype(int)
        ok = (ij[:, 0] < target.shape[1]) & (ij[:, 1] < target.shape[0])
        src[ij[ok, 1], ij[ok, 0]] = 1.0
        corr = np.fft.irfft2(F * np.conj(np.fft.rfft2(src)), s=target.shape)
        k = int(np.argmax(corr))
        score = float(corr.ravel()[k]) / max(ok.sum(), 1)
        if score > best[3]:
            dy, dx = divmod(k, target.shape[1])
            off = lo + np.array([dx, dy]) * cell - pts.min(0)
            best = (a, float(off[0]), float(off[1]), score)
    return best


def _camera_source(cam_id: str) -> tuple[str, bool, str]:
    """``(url or local path, is_file, space id)`` of the camera to calibrate."""
    from ..storage import get_storage

    with SessionLocal() as db:
        cam = db.get(Camera, cam_id)
        if cam is None:
            raise PipelineError("the camera was deleted")
        row = db.get(CameraStream, cam_id)
        source, url, space_id = cam.source, cam.rtsp_url, cam.space_id
        file_key = row.file_key if row is not None else None
    if source == "file":
        if not file_key:
            raise PipelineError("this camera has no video yet", "Upload the video first.")
        try:
            return str(get_storage().local_path(file_key)), True, space_id
        except FileNotFoundError:
            raise PipelineError("the camera's video is missing", "Upload the video again.") from None
    if source != "rtsp" or not url:
        raise PipelineError("automatic calibration needs a CCTV/IP stream or a video file")
    return url, False, space_id


def mark_failed(cam_id: str, message: str, hint: str | None = None) -> None:
    """Record why auto-calibration failed; an earlier calibration stays in use."""
    with SessionLocal() as db:
        cam = db.get(Camera, cam_id)
        if cam is None:
            return
        calib = {**(cam.calibration or {}), "auto_error": message[:500], "hint": hint}
        cam.calibration = calib
        if calib.get("homography") is not None:
            cam.status = "calibrated" if calib.get("quality") != "poor" else "calibration_poor"
        else:
            cam.status = "calibration_failed"
        db.commit()


def on_autocalibrate_failed(payload: dict[str, Any], error: str) -> None:
    """Job failure hook (``FAILURE_HOOKS["camera.autocalibrate"]``): the camera must not stay ``calibrating``."""
    cam_id = payload.get("camera_id")
    if not cam_id:
        return
    with SessionLocal() as db:
        cam = db.get(Camera, cam_id)
        stuck = cam is not None and cam.status == "calibrating"
    if stuck:
        first = (error or "failed").strip().splitlines()[0] if error else "failed"
        mark_failed(cam_id, f"automatic calibration failed: {first}"[:500])


def autocalibrate_job(ctx: JobContext) -> dict[str, Any]:  # pragma: no cover - needs camera + model
    from .streams import median_frame, streams

    cam_id = ctx.payload["camera_id"]
    try:
        source, is_file, space_id = _camera_source(cam_id)
        if not depth_available():
            raise PipelineError(*NO_DEPTH_MODEL)
        ctx.progress(0.05, "frames", "grabbing frames of an empty scene")
        live = streams.recent_frames(cam_id, n=30, max_s=15.0)  # a running stream: no second connection
        img = median_frame(live) if live and len(live) >= 5 else background_frame(source, is_file=is_file)
        hf, wf = img.shape[:2]
        ctx.progress(0.3, "depth", "estimating depth")
        depth, K = monocular_depth(img)
        h, w = depth.shape
        vs, us = np.mgrid[0:h:4, 0:w:4]
        d = depth[vs, us]
        ok = np.isfinite(d) & (d > 0.3) & (d < 30)
        x = (us[ok] - K[0, 2]) / K[0, 0] * d[ok]
        y = (vs[ok] - K[1, 2]) / K[1, 1] * d[ok]
        Pc = np.stack([x, y, d[ok]], 1)
        lower = Pc[vs[ok] > h * 0.5]
        plane = ransac_plane(lower, 0.04, normal_hint=np.array([0.0, -1.0, 0.0]), max_angle_deg=45)
        if plane is None:
            raise PipelineError("no floor visible in the camera image")
        n, dd, _ = plane
        height = abs(dd)
        R_up = rotation_between(n, np.array([0.0, 0.0, 1.0]))  # camera frame → gravity-aligned (z up)
        G = Pc @ R_up.T
        G[:, 2] += height
        walls = G[(G[:, 2] > 0.8) & (G[:, 2] < 2.5)]
        layout = load_live_layout(space_id)
        if layout is None or not layout.walls:
            raise PipelineError("publish the twin (with walls) before calibrating cameras automatically")
        ctx.progress(0.6, "register", "matching the view to the twin")
        target, lo = wall_raster(layout)
        yaw, tx, ty, score = register_2d(walls[:, :2], target, lo)
        Rz = np.array([[math.cos(yaw), -math.sin(yaw), 0], [math.sin(yaw), math.cos(yaw), 0], [0, 0, 1.0]])
        R_wc = Rz @ R_up                       # camera → world rotation
        t_wc = np.array([tx, ty, height])
        R_cw = R_wc.T
        t_cw = -R_cw @ t_wc
        H = homography_from_pose(K, R_cw, t_cw)
        # the depth map may be smaller than the frame: express the homography in the camera's own pixels
        H = H @ np.diag([w / wf, h / hf, 1.0])
        H = H / H[2, 2]
        quality = "good" if score > 0.5 else ("fair" if score > 0.3 else "poor")
        calib = {"homography": H.tolist(), "method": "auto", "registration_score": score, "quality": quality,
                 "camera_height_m": float(height), "pose": {"R_wc": R_wc.tolist(), "t_wc": t_wc.tolist()},
                 "intrinsics": K.tolist(), "intrinsics_size": [w, h], "image_size": [wf, hf]}
        with SessionLocal() as db:
            cam = db.get(Camera, cam_id)
            if cam is None:
                return {"skipped": "camera deleted"}
            cam.calibration = calib
            cam.image_size = [wf, hf]
            cam.status = "calibrated" if quality != "poor" else "calibration_poor"
            db.commit()
        streams.reconcile(cam_id)
        return {"quality": quality, "score": score, "camera_height_m": height}
    except PipelineError as e:
        mark_failed(cam_id, e.message, e.hint)
        raise
    except Exception as e:  # anything else (cancellation included) must not leave the camera "calibrating"
        mark_failed(cam_id, f"automatic calibration failed: {type(e).__name__}: {e}")
        raise
