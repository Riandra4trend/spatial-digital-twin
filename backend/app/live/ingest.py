"""The one way detections reach the live hub: project image points to the floor, then publish.

Used by the PRD 1 ingest API (``api/live.py``) and by the server-side camera streams (``live/streams.py``).
``CameraGeom`` is an immutable copy of what projection needs from a ``Camera`` row, so stream threads never touch
ORM objects or the database.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np

from .homography import apply_h, foot_point, plausible
from .hub import hub

# (local track id, x m, y m, role, confidence, level) as taken by ``SpaceLive.ingest``
Item = tuple[str | None, float, float, str, float, str]


@dataclass(frozen=True)
class CameraGeom:
    """Immutable projection data of one camera (safe to share across threads)."""

    id: str
    space_id: str
    level_id: str
    H: tuple[tuple[float, ...], ...] | None          # image px -> floor m (plan y up)
    image_size: tuple[int, int] | None               # resolution the homography was fitted at

    @classmethod
    def from_camera(cls, cam: Any) -> CameraGeom:
        calib = cam.calibration or {}
        H = calib.get("homography")
        size = calib.get("image_size") or cam.image_size
        return cls(
            id=cam.id, space_id=cam.space_id, level_id=cam.level_id or "L0",
            H=tuple(tuple(float(v) for v in row) for row in H) if H is not None else None,
            image_size=(int(size[0]), int(size[1])) if size else None,
        )

    @property
    def calibrated(self) -> bool:
        return self.H is not None


def to_calibration_px(cam: CameraGeom, pts: np.ndarray, frame_size: Sequence[int] | None) -> np.ndarray:
    """Scale pixel coordinates of a ``frame_size`` frame to the calibration resolution."""
    pts = np.asarray(pts, np.float64).reshape(-1, 2)
    if frame_size and cam.image_size:
        fw, fh = frame_size
        iw, ih = cam.image_size
        if fw > 0 and fh > 0 and (fw, fh) != (iw, ih):
            pts = pts * np.array([iw / fw, ih / fh])
    return pts


def floor_points(cam: CameraGeom, image_pts: Sequence[Sequence[float]], frame_size: Sequence[int] | None = None
                 ) -> np.ndarray:
    """Floor coordinates (N×2) of image points; rows are NaN where the camera is uncalibrated or the point is
    implausible (e.g. above the horizon)."""
    pts = np.asarray(image_pts, np.float64).reshape(-1, 2)
    out = np.full((len(pts), 2), np.nan)
    if cam.H is None or not len(pts):
        return out
    proj = apply_h(cam.H, to_calibration_px(cam, pts, frame_size))
    for i, (x, y) in enumerate(proj):
        if plausible(float(x), float(y)):
            out[i] = (x, y)
    return out


def project(cam: CameraGeom, dets: list[dict], frame_size: tuple[int, int] | None = None
            ) -> tuple[list[Item], int]:
    """Detections (dicts shaped like ``schemas.api.Detection``) to hub items. Returns ``(items, rejected)``.

    ``floor`` wins when present; otherwise the ``foot`` point (or the bottom centre of ``bbox``) is mapped through
    the homography, after scaling from ``frame_size`` to the calibration resolution.
    """
    items: list[Item] = []
    rejected = 0
    pending: list[tuple[dict, tuple[float, float]]] = []
    for d in dets:
        if d.get("floor") is not None:
            x, y = (float(v) for v in d["floor"])
            if plausible(x, y):
                items.append(_item(cam, d, x, y))
            else:
                rejected += 1
            continue
        fp = foot_point(d)
        if fp is None or cam.H is None:
            rejected += 1
            continue
        pending.append((d, fp))
    if pending:
        pts = floor_points(cam, [fp for _, fp in pending], frame_size)
        for (d, _), (x, y) in zip(pending, pts):
            if np.isnan(x):
                rejected += 1
            else:
                items.append(_item(cam, d, float(x), float(y)))
    return items, rejected


def _item(cam: CameraGeom, d: dict, x: float, y: float) -> Item:
    conf = d.get("confidence")
    return (d.get("track_id"), x, y, d.get("role") or "unknown", 1.0 if conf is None else float(conf), cam.level_id)


def publish(cam: CameraGeom, items: list[Item], t: float | None = None) -> None:
    """Hand items to the space's live state. Server-side sources pass no ``t``: it is stamped now, because the
    hub only fuses observations younger than 0.6 s."""
    hub.space(cam.space_id).ingest(cam.id, time.time() if t is None else t, items)
