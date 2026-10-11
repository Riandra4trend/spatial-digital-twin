"""Single/few-photo fallback: metric depth from single images (Depth Anything V2 metric-indoor Small on CPU).

Used for one or two photos, and as the last resort when structure-from-motion registers fewer than three views.
The sharpest image becomes the reference view with an identity pose. A second image joins only when its relative
pose can be recovered from feature matches (essential matrix) and the two depth predictions agree on the scale of
that motion; otherwise the result stays a single view.

This is an *estimate*: the scale comes from the network's indoor prior (10–30 % error on real photos is normal),
nothing is cross-checked between many views, and whatever the camera did not see is missing. Diagnostics carry
``single_view`` and a ``warning`` so quality reports can say so.
"""
from __future__ import annotations

import logging
import math
from typing import Any, Callable

import numpy as np

from ..bundle import PipelineError
from ..frames import Keyframe
from .base import Reconstruction, View

log = logging.getLogger("sdt.reconstruction")

WORK_MAX_SIDE = 640
MIN_DEPTH_M, MAX_DEPTH_M = 0.2, 10.0
EDGE_LOG_STEP = 0.06          # relative depth jump per pixel treated as an occlusion edge (flying pixels)
MIN_PAIR_INLIERS = 40
MAX_SCALE_DISAGREEMENT = 1.3  # the two views' depth predictions must agree on the baseline within 30 %
SPARSE_VOXEL_M = 0.02
WARNING = ("single-view estimate: depth comes from a learned model, not from measurements; sizes can be off by "
           "10–30 % and anything the camera did not see is missing")


def _depth_view(kf: Keyframe, md, mask: np.ndarray | None) -> View:
    import cv2

    img = kf.image()
    h, w = img.shape[:2]
    s = min(1.0, WORK_MAX_SIDE / max(w, h))
    size = (max(1, round(w * s)), max(1, round(h * s)))
    small = cv2.resize(img, size, interpolation=cv2.INTER_AREA) if s < 1.0 else img
    depth = md.predict(small)
    K = np.asarray(kf.K, np.float64).copy()
    K[0] *= size[0] / w
    K[1] *= size[1] / h
    logd = np.log(np.maximum(depth, 1e-3))
    grad = np.hypot(cv2.Sobel(logd, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(logd, cv2.CV_32F, 0, 1, ksize=3)) / 8.0
    valid = np.isfinite(depth) & (depth > MIN_DEPTH_M) & (depth < MAX_DEPTH_M) & (grad < EDGE_LOG_STEP)
    if mask is not None and np.any(mask):
        valid &= ~cv2.resize(mask.astype(np.uint8), size, interpolation=cv2.INTER_NEAREST).astype(bool)
    return View(kf=kf, K=K, T_wc=np.eye(4), depth=depth, conf=valid.astype(np.float32) * 0.5, color=small,
                valid=valid)


def _relative_pose(ref: View, other: View) -> tuple[np.ndarray, dict[str, Any]] | None:
    """Camera-to-world pose of ``other`` in ``ref``'s frame from SIFT matches + the essential matrix, with the
    baseline length taken from ``ref``'s predicted depth and checked against ``other``'s."""
    import cv2

    from .sfm_cpu import _match, _normalize

    def feats(v: View) -> tuple[np.ndarray, np.ndarray]:
        gray = cv2.cvtColor(v.color, cv2.COLOR_BGR2GRAY)
        kps, desc = cv2.SIFT_create(4000, contrastThreshold=0.02).detectAndCompute(gray, None)
        if desc is None or len(kps) < MIN_PAIR_INLIERS:
            return np.zeros((0, 2)), np.zeros((0, 128), np.float32)
        desc = desc / (np.abs(desc).sum(1, keepdims=True) + 1e-7)
        return np.array([k.pt for k in kps], np.float64), np.sqrt(desc).astype(np.float32)

    (xy1, d1), (xy2, d2) = feats(ref), feats(other)
    m = _match(d1, d2)
    if len(m) < MIN_PAIR_INLIERS:
        return None
    x1, x2 = _normalize(xy1[m[:, 0]], ref.K), _normalize(xy2[m[:, 1]], other.K)
    f = 0.5 * (ref.K[0, 0] + other.K[0, 0])
    E, inl = cv2.findEssentialMat(x1, x2, np.eye(3), method=cv2.USAC_MAGSAC, prob=0.9999, threshold=1.0 / f)
    if E is None or E.shape != (3, 3) or inl is None or inl.sum() < MIN_PAIR_INLIERS:
        return None
    keep = inl.ravel().astype(bool)
    x1, x2, px1, px2 = x1[keep], x2[keep], xy1[m[keep, 0]], xy2[m[keep, 1]]
    _, R, t, _ = cv2.recoverPose(E, x1, x2, np.eye(3))
    t = t.ravel() / max(np.linalg.norm(t), 1e-12)
    # unit-baseline triangulation (camera 1 = ref at the origin, camera 2 = other: x2 = R x1 + t)
    r1 = np.c_[x1, np.ones(len(x1))]
    r2 = np.c_[x2, np.ones(len(x2))] @ R
    c2 = -R.T @ t
    A = np.stack([r1, -r2], 2)                                   # r1 s - r2 u = c2
    su = np.einsum("nij,nj->ni", np.linalg.pinv(A), np.tile(c2, (len(r1), 1)))
    ang = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", r1 / np.linalg.norm(r1, axis=1, keepdims=True),
                                                 r2 / np.linalg.norm(r2, axis=1, keepdims=True)), -1, 1)))
    ok = (su[:, 0] > 0) & (su[:, 1] > 0) & (ang > 1.0)
    if ok.sum() < MIN_PAIR_INLIERS or float(np.median(ang[ok])) < 2.0:
        return None
    z1_unit = su[ok, 0]                                          # ray 1 has z = 1, so s is the depth in ref
    P1 = r1[ok] * su[ok, 0:1]
    z2_unit = (P1 @ R.T + t)[:, 2]

    def sample(v: View, px: np.ndarray) -> np.ndarray:
        u = np.clip(np.round(px[:, 0]).astype(int), 0, v.depth.shape[1] - 1)
        w_ = np.clip(np.round(px[:, 1]).astype(int), 0, v.depth.shape[0] - 1)
        return np.where(v.valid[w_, u], v.depth[w_, u], np.nan)

    s1 = np.nanmedian(sample(ref, px1[ok]) / z1_unit)
    s2 = np.nanmedian(sample(other, px2[ok]) / z2_unit)
    if not (np.isfinite(s1) and np.isfinite(s2)) or s1 <= 0 or s2 <= 0:
        return None
    agree = max(s1, s2) / min(s1, s2)
    if agree > MAX_SCALE_DISAGREEMENT:
        return None
    sc = math.sqrt(s1 * s2)
    T_cw = np.eye(4)
    T_cw[:3, :3], T_cw[:3, 3] = R, sc * t
    info = {"inliers": int(keep.sum()), "baseline_m": round(sc, 3), "scale_agreement": round(agree, 3),
            "median_angle_deg": round(float(np.median(ang[ok])), 2)}
    return np.linalg.inv(T_cw), info


def _cloud(views: list[View]) -> tuple[np.ndarray, np.ndarray]:
    from ..geometry3d import backproject, voxel_downsample

    pts, cols = [], []
    for v in views:
        P, flat = backproject(v.depth, v.K, v.T_wc, step=2, mask=v.valid, dmin=MIN_DEPTH_M, dmax=MAX_DEPTH_M)
        pts.append(P)
        cols.append(v.color.reshape(-1, 3)[flat])
    P, C = np.concatenate(pts), np.concatenate(cols)
    Pd, Cd, _ = voxel_downsample(P, SPARSE_VOXEL_M, C)
    return Pd, Cd


def reconstruct_mono(keyframes: list[Keyframe], masks: dict[int, np.ndarray],
                     progress: Callable[[float, str | None], None] | None = None) -> Reconstruction:
    """Metric single-view (or two-view) reconstruction. The cloud is returned as ``sparse_points`` so fusion
    keeps it as is (one or two depth maps are not "dense" in the multi-view sense)."""
    import cv2

    from ...vision.mono_depth import get_mono_depth

    if not keyframes:
        raise PipelineError("no usable image for a single-view estimate")
    md = get_mono_depth()
    if md is None:
        raise PipelineError("no monocular depth model is installed",
                            "Install the Depth Anything V2 model (Admin › Engine room), or add 20–60 overlapping photos.")
    ranked = sorted(keyframes, key=lambda k: -float(k.sharpness or 0.0))
    if progress:
        progress(0.05, "estimating depth")
    ref = _depth_view(ranked[0], md, masks.get(ranked[0].idx))
    views, pair_info = [ref], None
    for k, kf in enumerate(ranked[1:4], 1):    # one partner at most; try the next sharpest few
        if progress:
            progress(0.2 + 0.2 * k, "matching a second photo")
        other = _depth_view(kf, md, masks.get(kf.idx))
        try:
            res = _relative_pose(ref, other)
        except cv2.error:
            res = None
        if res is not None:
            other.T_wc, pair_info = res
            views.append(other)
            break
    if int(ref.valid.sum()) < 1000:
        raise PipelineError("the depth estimate found no usable surfaces", "Take the photo from further away, with light.")
    P, C = _cloud(views)
    if progress:
        progress(1.0, "single-view estimate ready")
    diag: dict[str, Any] = {"method_detail": "mono-depth", "views": len(views), "registered": len(views),
                            "total": len(keyframes), "points": int(len(P)), "single_view": len(views) == 1,
                            "depth_model": md.name, "warning": WARNING}
    if pair_info:
        diag["second_view"] = pair_info
    lab: list[dict[str, Any]] = []
    for v in views:
        d = np.where(v.valid, v.depth, np.nan)
        lo, hi = np.nanpercentile(d, 2), np.nanpercentile(d, 98)
        norm = np.clip((np.nan_to_num(d, nan=hi) - lo) / max(hi - lo, 1e-6), 0, 1)
        img = cv2.applyColorMap((norm * 255).astype(np.uint8), cv2.COLORMAP_TURBO)
        img[~v.valid] = (40, 30, 30)
        lab.append({"kind": "image", "name": f"mono_{v.kf.idx}", "label": "Estimated depth (near = blue, far = red)",
                    "bgr": img, "people": False})
    lab.append({"kind": "json", "name": "mono", "label": "Single-view depth estimate", "data": diag})
    log.info("mono: %d view(s), %d points", len(views), len(P))
    return Reconstruction(views=views, method="mono", world="arbitrary", metric=True, scale_source="model",
                          sparse_points=P, sparse_colors=C, diagnostics=diag, lab=lab)
