"""CPU fallback with device poses but no depth sensor: two-view semi-global matching between keyframe pairs.

Each keyframe is paired with a neighbour whose pose gives a useful baseline (8–50 cm, small rotation);
the pair is rectified with the known relative pose, SGBM computes disparity, and the points are re-projected
into the keyframe's own image to form a (semi-dense) metric depth map.

Also used to densify CPU structure-from-motion (:mod:`.sfm_cpu`): the caller passes posed copies of the
keyframes and overrides the world/scale description of the result.
"""
from __future__ import annotations

import math

import numpy as np

from ..bundle import PipelineError
from ..frames import Keyframe
from .base import Reconstruction, View

WORK_WIDTH = 640


def _pair_for(i: int, kfs: list[Keyframe], window: int | None = 10) -> int | None:
    """Neighbour with a useful *sideways* baseline: motion along the viewing direction puts the epipole inside
    the image and makes rectified stereo degenerate. ``window`` limits the search to ±window list positions
    (ordered captures); None searches every keyframe (unordered photo sets)."""
    a = kfs[i].T_wc
    a_inv = np.linalg.inv(a)
    best, best_score = None, 1e9
    lo, hi = (0, len(kfs)) if window is None else (max(0, i - window), min(len(kfs), i + window + 1))
    for j in range(lo, hi):
        if j == i:
            continue
        b = kfs[j].T_wc
        base_cam = (a_inv @ np.r_[b[:3, 3], 1.0])[:3]  # camera j's centre in camera i's frame
        base = float(np.linalg.norm(base_cam))
        if base < 1e-6:
            continue
        lateral = float(np.hypot(base_cam[0], base_cam[1]) / base)
        cosang = (np.trace(a[:3, :3].T @ b[:3, :3]) - 1) / 2
        rot = math.degrees(math.acos(max(-1.0, min(1.0, cosang))))
        if not (0.06 <= base <= 0.6) or rot > 30 or lateral < 0.7:
            continue
        score = abs(base * lateral - 0.2) + rot / 45 + (1 - lateral)
        if score < best_score:
            best, best_score = j, score
    return best


def stereo_depth(kf1: Keyframe, kf2: Keyframe, mask1: np.ndarray | None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Depth map for kf1 (at WORK_WIDTH) from the pair (kf1, kf2). Returns (depth, K_small, colour).

    The two keyframes may differ in size or orientation (photo sets mix portrait and landscape): each image is
    scaled with its own factor, chosen so both have about the same focal length in pixels, and only the
    rectification output uses kf1's working size.
    """
    import cv2

    img1, img2 = kf1.image(), kf2.image()
    h1, w1 = img1.shape[:2]
    h2, w2 = img2.shape[:2]
    s1 = WORK_WIDTH / w1
    size = (WORK_WIDTH, max(1, int(round(h1 * s1))))
    f1 = float(kf1.K[0, 0]) * s1
    s2 = f1 / max(float(kf2.K[0, 0]), 1e-6)
    s2 = min(s2, 2.0 * WORK_WIDTH / max(w2, h2))  # never upsample the partner beyond 2x the working width
    size2 = (max(1, int(round(w2 * s2))), max(1, int(round(h2 * s2))))
    g1 = cv2.cvtColor(cv2.resize(img1, size, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    g2 = cv2.cvtColor(cv2.resize(img2, size2, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    K1, K2 = kf1.K.astype(np.float64).copy(), kf2.K.astype(np.float64).copy()
    K1[0] *= size[0] / w1
    K1[1] *= size[1] / h1
    K2[0] *= size2[0] / w2
    K2[1] *= size2[1] / h2
    T_c2c1 = np.linalg.inv(kf2.T_wc) @ kf1.T_wc
    R = np.ascontiguousarray(T_c2c1[:3, :3], dtype=np.float64)
    T = np.ascontiguousarray(T_c2c1[:3, 3].reshape(3, 1), dtype=np.float64)
    dist = np.zeros((5, 1))
    R1, R2, P1, P2, Q, _, _ = cv2.stereoRectify(K1, dist, K2, dist, size, R, T, flags=cv2.CALIB_ZERO_DISPARITY, alpha=0)
    m1x, m1y = cv2.initUndistortRectifyMap(K1, dist, R1, P1, size, cv2.CV_32FC1)
    m2x, m2y = cv2.initUndistortRectifyMap(K2, dist, R2, P2, size, cv2.CV_32FC1)
    r1 = cv2.remap(g1, m1x, m1y, cv2.INTER_LINEAR)
    r2 = cv2.remap(g2, m2x, m2y, cv2.INTER_LINEAR)
    # vertical rectification flips the roles of x/y; SGBM needs horizontal epipolar lines
    horizontal = abs(P2[0, 3]) >= abs(P2[1, 3])
    if not horizontal:
        r1, r2 = r1.T.copy(), r2.T.copy()
    num_disp = 16 * 12
    sgbm = cv2.StereoSGBM_create(minDisparity=0, numDisparities=num_disp, blockSize=5, P1=8 * 25, P2=32 * 25,
                                 disp12MaxDiff=1, uniquenessRatio=12, speckleWindowSize=80, speckleRange=2,
                                 mode=cv2.STEREO_SGBM_MODE_SGBM_3WAY)
    # Which rectified image is the left one depends on the motion; mirroring both images swaps the roles.
    # Each configuration is matched both ways and only left-right consistent disparities are kept.
    best = None
    for a, b, flip in ((r1, r2, False), (r1[:, ::-1].copy(), r2[:, ::-1].copy(), True)):
        d_left = sgbm.compute(a, b).astype(np.float32) / 16.0
        d_right = sgbm.compute(b[:, ::-1].copy(), a[:, ::-1].copy()).astype(np.float32)[:, ::-1] / 16.0
        valid = d_left > 1.0
        ys, xs = np.nonzero(valid)
        xr = np.round(xs - d_left[ys, xs]).astype(int)
        inside = (xr >= 0) & (xr < d_left.shape[1])
        agree = np.zeros_like(valid)
        ok = inside.copy()
        ok[inside] = np.abs(d_left[ys[inside], xs[inside]] - d_right[ys[inside], xr[inside]]) <= 1.0
        agree[ys[ok], xs[ok]] = True
        if flip:
            d_left, agree = d_left[:, ::-1], agree[:, ::-1]
        if best is None or agree.sum() > best[1].sum():
            best = (d_left, agree)
    disp, valid = best
    if not horizontal:
        disp, valid = disp.T, valid.T
    f = P1[0, 0] if horizontal else P1[1, 1]
    baseline = float(np.linalg.norm(T))
    z_rect = np.where(valid, f * baseline / np.maximum(disp, 1e-3), np.nan)
    vs, us = np.nonzero(np.isfinite(z_rect) & (z_rect > 0.3) & (z_rect < 12.0))
    z = z_rect[vs, us]
    x = (us - P1[0, 2]) / P1[0, 0] * z
    y = (vs - P1[1, 2]) / P1[1, 1] * z
    P_rect = np.stack([x, y, z], 1)
    P_cam1 = P_rect @ R1  # rectified -> camera 1 (R1 maps camera-1 to rectified)
    depth = np.full((size[1], size[0]), np.nan, np.float32)
    zc = P_cam1[:, 2]
    ok = zc > 0.2
    u = np.round(K1[0, 0] * P_cam1[ok, 0] / zc[ok] + K1[0, 2]).astype(int)
    v = np.round(K1[1, 1] * P_cam1[ok, 1] / zc[ok] + K1[1, 2]).astype(int)
    zz = zc[ok]
    inb = (u >= 0) & (u < size[0]) & (v >= 0) & (v < size[1])
    u, v, zz = u[inb], v[inb], zz[inb]
    order = np.argsort(-zz)  # nearest wins when written last
    depth[v[order], u[order]] = zz[order]
    if mask1 is not None:
        m = cv2.resize(mask1.astype(np.uint8), size, interpolation=cv2.INTER_NEAREST).astype(bool)
        depth[m] = np.nan
    color = cv2.resize(img1, size, interpolation=cv2.INTER_AREA)
    return depth, K1, color


def reconstruct_stereo(keyframes: list[Keyframe], masks: dict[int, np.ndarray], progress=None, *,
                       world: str = "ar", metric: bool = True, scale_source: str = "device_poses",
                       window: int | None = 10, min_keyframes: int = 8, min_views: int = 5,
                       max_views: int | None = None) -> Reconstruction:
    """Depth maps for posed keyframes. The defaults describe AR captures (metric, gravity-aligned device poses);
    :mod:`.sfm_cpu` passes its own world/scale description, ``window=None`` for unordered photo sets and
    ``max_views`` to bound the work (every keyframe can still serve as a stereo partner)."""
    kfs = [k for k in keyframes if k.T_wc is not None]
    if len(kfs) < min_keyframes:
        raise PipelineError("too few tracked keyframes for stereo reconstruction")
    refs = list(range(len(kfs)))
    if max_views is not None and len(kfs) > max_views:
        refs = sorted(set(np.linspace(0, len(kfs) - 1, max_views).round().astype(int).tolist()))
    views: list[View] = []
    for n, i in enumerate(refs):
        kf = kfs[i]
        j = _pair_for(i, kfs, window)
        if j is not None:
            try:
                depth, K, color = stereo_depth(kf, kfs[j], masks.get(kf.idx))
            except Exception:  # degenerate geometry for this pair
                depth = None
            if depth is not None:
                valid = np.isfinite(depth)
                if valid.mean() >= 0.05:
                    views.append(View(kf=kf, K=K, T_wc=kf.T_wc, depth=depth, conf=valid.astype(np.float32) * 0.6,
                                      color=color, valid=valid))
        if progress:
            progress((n + 1) / len(refs), f"stereo {n + 1}/{len(refs)}")
    if len(views) < min_views:
        raise PipelineError("stereo matching found too little texture", "Scan with more light or use a LiDAR phone.")
    return Reconstruction(views=views, method="stereo", world=world, metric=metric, scale_source=scale_source,
                          diagnostics={"views": len(views), "pairs_tried": len(refs)})
