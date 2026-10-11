"""Choose and run a reconstruction method, falling back when one fails or is weak (PRD: COLMAP/GLOMAP is the
classical fallback "when the feed-forward result is weak").

Order: MapAnything (GPU) → sensor depth with device poses (``lidar``) → two-view stereo on device poses →
COLMAP (binary) → CPU structure-from-motion (no device poses, ≥ 3 images) → single-view metric depth (``mono``:
the only option for one or two photos, otherwise the last resort).
"""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

from ...jobs.queue import JobCancelled
from ..bundle import CaptureBundle, PipelineError
from ..capabilities import capabilities
from ..frames import Keyframe
from .base import Reconstruction

log = logging.getLogger("sdt.reconstruction")


def _is_photo_set(bundle: CaptureBundle) -> bool:
    return getattr(bundle, "kind", None) == "photo_set" or bool(getattr(bundle, "photos", None))


def plan_methods(bundle: CaptureBundle, force: str | None = None, n_keyframes: int | None = None) -> list[str]:
    """Methods to try, best first. ``n_keyframes`` (None = plenty) gates the image-only methods: SfM needs at
    least three images, a single-view estimate needs one."""
    caps = capabilities()
    n = 1_000_000 if n_keyframes is None else n_keyframes
    order: list[str] = []
    if caps["mapanything"]:
        order.append("mapanything")
    if bundle.has_poses and bundle.has_depth:
        order.append("lidar")
    if bundle.has_poses:
        order.append("stereo")
    if caps["colmap"]:
        order.append("colmap")
    if not bundle.has_poses and n >= 3:
        order.append("sfm_cpu")
    if caps.get("mono_depth") and n >= 1:
        order.append("mono")
    if force:
        order = [force] + [m for m in order if m != force]
    return order


def assess(rec: Reconstruction) -> tuple[bool, str]:
    if rec.dense:
        n = sum(int(np.count_nonzero(v.valid)) if v.valid is not None else 0 for v in rec.views)
        if n < 20_000:
            return False, f"only {n} valid depth samples"
    else:
        need = 3000
        if rec.method == "sfm_cpu" and not rec.diagnostics.get("ordered", True) and rec.diagnostics.get("total", 0) <= 40:
            need = 1500  # a small photo set gives fewer (but well-triangulated) points
        if rec.sparse_points is None or len(rec.sparse_points) < need:
            return False, "too few reconstructed points"
    rms = rec.diagnostics.get("alignment_rms_m") or rec.diagnostics.get("ar_alignment_rms_m")
    if rms is not None and rms > 0.25:
        return False, f"disagrees with device tracking (camera RMS {rms:.2f} m)"
    return True, "ok"


def _run(method: str, keyframes: list[Keyframe], bundle: CaptureBundle, masks: dict[int, np.ndarray],
         workdir: Path, progress) -> Reconstruction:
    if method == "mapanything":
        from .mapanything import reconstruct_mapanything

        return reconstruct_mapanything(keyframes, bundle, masks, progress)
    if method == "lidar":
        from .lidar import reconstruct_lidar

        return reconstruct_lidar(keyframes, bundle, masks)
    if method == "stereo":
        from .stereo import reconstruct_stereo

        return reconstruct_stereo(keyframes, masks, progress)
    if method == "colmap":
        from .colmap import reconstruct_colmap

        return reconstruct_colmap(keyframes, workdir, progress)
    if method == "sfm_cpu":
        from .sfm_cpu import reconstruct_sfm_cpu

        hints = (bundle.manifest or {}).get("capture_hints") or {}
        height = hints.get("camera_height_m")
        return reconstruct_sfm_cpu(keyframes, masks, workdir, progress, ordered=not _is_photo_set(bundle),
                                   camera_height_m=float(height) if height else None)
    if method == "mono":
        from .mono import reconstruct_mono

        return reconstruct_mono(keyframes, masks, progress)
    raise PipelineError(f"unknown reconstruction method '{method}'")


def reconstruct(keyframes: list[Keyframe], bundle: CaptureBundle, masks: dict[int, np.ndarray], workdir: Path,
                progress=None, force: str | None = None) -> Reconstruction:
    methods = plan_methods(bundle, force, len(keyframes))
    if not methods:
        raise PipelineError(
            "no reconstruction method is available for this capture",
            "Record with the capture app (device poses), install MapAnything on a GPU worker, or install COLMAP.")
    errors: list[str] = []
    for m in methods:
        try:
            rec = _run(m, keyframes, bundle, masks, workdir, progress)
        except JobCancelled:
            raise  # a cancelled job must stop, not fall through to the next method
        except PipelineError as e:
            errors.append(f"{m}: {e.message}")
            continue
        except Exception as e:  # noqa: BLE001 - a crashing backend must not stop the fallbacks
            log.exception("%s reconstruction crashed", m)
            errors.append(f"{m}: {type(e).__name__}: {e}")
            continue
        ok, why = assess(rec)
        if ok:
            rec.diagnostics["fallback_errors"] = errors
            return rec
        errors.append(f"{m}: {why}")
    hint = ("Take 20–60 overlapping photos while walking around the room." if _is_photo_set(bundle)
            else "Walk slower, add light, cover the room twice, or use a LiDAR phone.")
    raise PipelineError("3D reconstruction failed (" + "; ".join(errors) + ")", hint)
