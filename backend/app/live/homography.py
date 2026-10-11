"""Image ↔ floor mapping for fixed cameras (manual 4-point calibration or from an estimated camera pose)."""
from __future__ import annotations

import math
from typing import Any

import numpy as np


def fit_homography(image_pts: list[tuple[float, float]], floor_pts: list[tuple[float, float]]) -> dict[str, Any]:
    """Least-squares (RANSAC with ≥ 6 points) homography from image pixels to floor metres."""
    import cv2

    if len(image_pts) != len(floor_pts) or len(image_pts) < 4:
        raise ValueError("need at least four matching image/floor points")
    src = np.asarray(image_pts, np.float64)
    dst = np.asarray(floor_pts, np.float64)
    if np.linalg.matrix_rank(np.c_[src, np.ones(len(src))]) < 3 or np.linalg.matrix_rank(np.c_[dst, np.ones(len(dst))]) < 3:
        raise ValueError("points are collinear; pick four corners spread over the floor")
    method = cv2.RANSAC if len(src) >= 6 else 0
    H, mask = cv2.findHomography(src, dst, method, 0.25)
    if H is None or not np.all(np.isfinite(H)):
        raise ValueError("could not fit a homography; check the point pairs")
    proj = apply_h(H, src)
    err = np.linalg.norm(proj - dst, axis=1)
    inl = mask.ravel().astype(bool) if mask is not None else np.ones(len(src), bool)
    rms = float(np.sqrt(np.mean(err[inl] ** 2)))
    cond = float(np.linalg.cond(H))
    return {"homography": H.tolist(), "rms_error_m": rms, "max_error_m": float(err.max()),
            "inliers": int(inl.sum()), "points": len(src), "condition": cond,
            "quality": "good" if rms < 0.15 else ("fair" if rms < 0.4 else "poor")}


def apply_h(H: np.ndarray | list, pts: np.ndarray | list) -> np.ndarray:
    H = np.asarray(H, np.float64)
    P = np.asarray(pts, np.float64).reshape(-1, 2)
    hom = np.c_[P, np.ones(len(P))] @ H.T
    w = hom[:, 2:3]
    w[np.abs(w) < 1e-12] = 1e-12
    return hom[:, :2] / w


def floor_to_image(H: np.ndarray | list, pts) -> np.ndarray:
    return apply_h(np.linalg.inv(np.asarray(H, np.float64)), pts)


def homography_from_pose(K: np.ndarray, R_wc: np.ndarray, t_wc: np.ndarray) -> np.ndarray:
    """Image → floor (z = 0) homography for a camera with world-to-camera rotation/translation (OpenCV axes)."""
    P = K @ np.c_[R_wc[:, 0], R_wc[:, 1], t_wc.reshape(3)]  # floor → image
    return np.linalg.inv(P) / np.linalg.inv(P)[2, 2]


def foot_point(det: dict[str, Any]) -> tuple[float, float] | None:
    if det.get("foot") is not None:
        return tuple(det["foot"])  # type: ignore[return-value]
    b = det.get("bbox")
    if b is not None:
        x1, y1, x2, y2 = b
        return ((x1 + x2) / 2.0, max(y1, y2))
    return None


def plausible(x: float, y: float) -> bool:
    return math.isfinite(x) and math.isfinite(y) and abs(x) < 10_000 and abs(y) < 10_000
