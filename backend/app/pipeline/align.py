"""Bringing a reconstruction into plan coordinates (z up, floor at z = 0, walls along the axes) at metric scale.

Scale sources, best first (DT-FR-03): a tape-measured reference distance tapped in AR, a printed ArUco marker,
device poses / LiDAR (already metric), the model's metric estimate, and finally a camera-height prior
(a walkthrough is filmed at ~1.35 m) that always asks the reviewer to verify.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .bundle import PipelineError
from .geometry3d import Y_UP_TO_Z_UP, rotation_between, rot_z, transform
from .reconstruction.base import Reconstruction

log = logging.getLogger("sdt.align")
CAMERA_HEIGHT_PRIOR = 1.35


@dataclass
class Alignment:
    T: np.ndarray                 # reconstruction frame -> plan frame (includes the metric scale)
    scale: float
    scale_source: str
    ceiling_height: float | None
    yaw_deg: float
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def apply(self, P: np.ndarray) -> np.ndarray:
        return transform(self.T, P)

    def rotate(self, N: np.ndarray) -> np.ndarray:
        R = self.T[:3, :3] / self.scale
        return N @ R.T


def _peaks(z: np.ndarray, lo: float, hi: float, bin_m: float = 0.02) -> list[tuple[float, int]]:
    if len(z) == 0 or hi <= lo:
        return []
    bins = np.arange(lo, hi + bin_m, bin_m)
    hist, edges = np.histogram(z, bins=bins)
    if hist.size < 3:
        return []
    k = np.convolve(hist, [1, 2, 1], mode="same")
    peaks = [(float((edges[i] + edges[i + 1]) / 2), int(k[i])) for i in range(1, len(k) - 1)
             if k[i] >= k[i - 1] and k[i] >= k[i + 1] and k[i] > 0]
    return peaks


def _up_rotation(rec: Reconstruction, P: np.ndarray, N: np.ndarray) -> tuple[np.ndarray, str]:
    if rec.world == "ar":
        return Y_UP_TO_Z_UP[:3, :3], "gravity (device)"
    down = np.mean([v.T_wc[:3, 1] for v in rec.views], axis=0)  # OpenCV camera +y points down in the image
    if np.linalg.norm(down) < 0.3:
        raise PipelineError("could not determine which way is up", "Hold the phone upright while recording.")
    up0 = -down / np.linalg.norm(down)
    # refine with the dominant horizontal surface (floor / tables)
    cos = np.abs(N @ up0)
    horiz = N[cos > math.cos(math.radians(25))]
    if len(horiz) > 200:
        horiz = horiz * np.sign(horiz @ up0)[:, None]
        n = horiz.mean(0)
        n /= np.linalg.norm(n)
        if np.degrees(np.arccos(np.clip(n @ up0, -1, 1))) < 20:
            up0 = n
    return rotation_between(up0, np.array([0.0, 0.0, 1.0])), "camera orientation + horizontal surfaces"


def _yaw(Nz: np.ndarray, Pz: np.ndarray) -> tuple[float, float]:
    vertical = np.abs(Nz[:, 2]) < 0.25
    if vertical.sum() > 300:
        ang = np.degrees(np.arctan2(Nz[vertical, 1], Nz[vertical, 0])) % 90.0
        hist, _ = np.histogram(ang, bins=90, range=(0, 90))
        sm = np.convolve(np.r_[hist[-3:], hist, hist[:3]], np.ones(5) / 5, mode="same")[3:-3]
        peak = int(np.argmax(sm))
        # sub-bin refinement with neighbouring bins (circular)
        a, b, c = sm[(peak - 1) % 90], sm[peak], sm[(peak + 1) % 90]
        off = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) != 0 else 0.0
        yaw = (peak + 0.5 + off) % 90.0
        strength = float(sm[peak] / max(sm.mean(), 1e-6))
        return (yaw if yaw <= 45 else yaw - 90), strength
    import cv2

    pts = Pz[:, :2].astype(np.float32)
    if len(pts) < 3:
        return 0.0, 0.0
    (_, _), (_, _), ang = cv2.minAreaRect(pts)
    return float(((ang + 45) % 90) - 45), 0.5


def align(rec: Reconstruction, P: np.ndarray, N: np.ndarray, scale: float = 1.0) -> Alignment:
    R0, up_src = _up_rotation(rec, P, N)
    Q = (P @ R0.T) * scale
    Nq = N @ R0.T
    horiz = np.abs(Nq[:, 2]) > 0.85
    zh = Q[horiz, 2] if horiz.sum() > 100 else Q[:, 2]
    z_lo, z_hi = np.percentile(zh, 0.5), np.percentile(zh, 99.5)
    peaks = _peaks(zh, z_lo - 0.1, z_hi + 0.1)
    total = max(len(zh), 1)
    floor_candidates = [p for p in peaks if p[1] >= 0.03 * total] or peaks
    if not floor_candidates:
        raise PipelineError("no floor found in the scan", "Make sure the floor is visible while you walk.")
    floor_z = min(floor_candidates)[0]
    near = np.abs(zh - floor_z) < 0.04
    if near.sum() > 50:
        floor_z = float(np.median(zh[near]))
    ceiling = None
    ceil_peaks = [p for p in peaks if p[0] > floor_z + 1.9 and p[1] >= 0.01 * total]
    if ceil_peaks:
        # the best-supported peak, not the highest: ceilings of other rooms seen through doorways are higher
        top = max(ceil_peaks, key=lambda p: p[1])[0]
        near_c = np.abs(zh - top) < 0.04
        ceiling = float(np.median(zh[near_c])) - floor_z if near_c.sum() > 50 else top - floor_z
    yaw, strength = _yaw(Nq, Q)
    Rz = rot_z(-math.radians(yaw))
    R = Rz @ R0
    Qr = (P @ R.T) * scale
    Qr[:, 2] -= floor_z
    band = (Qr[:, 2] > 0.3) & (Qr[:, 2] < (ceiling or 2.6) - 0.1)
    xy = Qr[band, :2] if band.sum() > 100 else Qr[:, :2]
    ox, oy = np.percentile(xy[:, 0], 0.5), np.percentile(xy[:, 1], 0.5)
    T = np.eye(4)
    T[:3, :3] = scale * R
    T[:3, 3] = [-ox, -oy, -floor_z]
    return Alignment(T=T, scale=scale, scale_source=rec.scale_source, ceiling_height=ceiling, yaw_deg=yaw,
                     diagnostics={"up": up_src, "manhattan_strength": strength, "floor_peaks": len(peaks)})


def camera_height_scale(rec: Reconstruction, P: np.ndarray, N: np.ndarray) -> float:
    """Scale making the median camera height equal to the walkthrough prior (only for non-metric SfM)."""
    a = align(rec, P, N, 1.0)
    cams = np.array([v.T_wc[:3, 3] for v in rec.views])
    h = np.median(a.apply(cams)[:, 2])
    if not np.isfinite(h) or h <= 1e-3:
        raise PipelineError("could not estimate the scale of the scan", "Enter one reference distance in the review step.")
    return CAMERA_HEIGHT_PRIOR / float(h)


def aruco_scale(rec: Reconstruction, size_m: float, marker_id: int | None = None) -> tuple[float, int, float] | None:
    """Metric correction from a printed marker: lift its corners with the reconstruction depth.

    Returns (factor, observations, relative spread) or None.
    """
    sides = []
    for v in rec.views:
        if v.depth is None or not v.kf.aruco:
            continue
        sx = v.depth.shape[1] / v.kf.size[0]
        sy = v.depth.shape[0] / v.kf.size[1]
        for mid, corners in v.kf.aruco.items():
            if marker_id is not None and mid != marker_id:
                continue
            uv = corners * [sx, sy]
            us, vs = np.clip(uv[:, 0].astype(int), 0, v.depth.shape[1] - 1), np.clip(uv[:, 1].astype(int), 0, v.depth.shape[0] - 1)
            d = v.depth[vs, us]
            if not np.all(np.isfinite(d)) or np.any(d <= 0):
                continue
            x = (uv[:, 0] - v.K[0, 2]) / v.K[0, 0] * d
            y = (uv[:, 1] - v.K[1, 2]) / v.K[1, 1] * d
            Pc = np.stack([x, y, d], 1)
            lens = np.linalg.norm(Pc - np.roll(Pc, -1, axis=0), axis=1)
            if lens.min() > 0 and lens.max() / lens.min() < 1.3:  # reject oblique / bad depth samples
                sides.extend(lens.tolist())
    if len(sides) < 8:
        return None
    med = float(np.median(sides))
    spread = float(np.std(sides) / med)
    return size_m / med, len(sides) // 4, spread


def reference_scale(rec: Reconstruction, ref: dict[str, Any]) -> float | None:
    """The capture app's tapped points are in AR-world metres; the reconstruction is in that frame when
    ``rec.world == 'ar'``, so the factor corrects residual scale drift."""
    if rec.world != "ar" or ref.get("type") != "distance":
        return None
    p1, p2 = np.asarray(ref["p1"], float), np.asarray(ref["p2"], float)
    d = float(np.linalg.norm(p1 - p2))
    if d < 0.05:
        return None
    return float(ref["meters"]) / d
