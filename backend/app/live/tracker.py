"""Per-camera tracking of detector boxes: IoU + centre distance, solved with the Hungarian algorithm.

Stable per-camera ids matter downstream: the hub's fusion keeps one avatar per ``(camera, local id)``. Detection
often runs at only 2-4 Hz on a CPU, so a walking person can move far enough between frames for the IoU to drop to
zero; the centre distance (relative to the person's height) keeps them matched. A constant-velocity prediction
helps with fast walkers and short misses. Tracks are confirmed after ``min_hits`` sightings and dropped when unseen
for ``max_age_s``.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Iterable, Protocol

import numpy as np
from scipy.optimize import linear_sum_assignment


class _Box(Protocol):
    x1: float
    y1: float
    x2: float
    y2: float
    score: float


@dataclass(frozen=True)
class TrackedBox:
    """One detection of the current frame with the id of the track it belongs to."""

    id: str
    x1: float
    y1: float
    x2: float
    y2: float
    score: float
    confirmed: bool
    hits: int

    @property
    def foot(self) -> tuple[float, float]:
        return (self.x1 + self.x2) / 2.0, self.y2

    def as_list(self) -> list[float]:
        return [self.x1, self.y1, self.x2, self.y2]


@dataclass
class _Track:
    num: int
    box: np.ndarray            # x1, y1, x2, y2
    score: float
    first_t: float
    last_t: float
    hits: int = 1
    velocity: np.ndarray = field(default_factory=lambda: np.zeros(2))  # centre, px/s

    def predicted(self, t: float) -> np.ndarray:
        dt = min(max(t - self.last_t, 0.0), 1.0)
        shift = self.velocity * dt
        return self.box + np.array([shift[0], shift[1], shift[0], shift[1]])


def _centre(b: np.ndarray) -> np.ndarray:
    return np.array([(b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0])


def iou_matrix(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Pairwise IoU of boxes ``a`` (N×4) and ``b`` (M×4) in x1, y1, x2, y2."""
    if len(a) == 0 or len(b) == 0:
        return np.zeros((len(a), len(b)))
    x1 = np.maximum(a[:, None, 0], b[None, :, 0])
    y1 = np.maximum(a[:, None, 1], b[None, :, 1])
    x2 = np.minimum(a[:, None, 2], b[None, :, 2])
    y2 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
    area_a = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    area_b = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    return inter / np.maximum(area_a[:, None] + area_b[None, :] - inter, 1e-9)


class Tracker:
    """Assigns stable ids (``"<prefix><n>"``) to per-frame person boxes of one camera.

    Not thread-safe: one camera's frames are processed one at a time.
    """

    def __init__(self, max_age_s: float = 1.5, min_hits: int = 2, iou_min: float = 0.1, dist_max: float = 0.75,
                 prefix: str = "") -> None:
        self.max_age_s, self.min_hits = max_age_s, min_hits
        self.iou_min, self.dist_max = iou_min, dist_max
        self.prefix = prefix
        self._tracks: list[_Track] = []
        self._ids = itertools.count(1)

    def reset(self, prefix: str | None = None) -> None:
        """Forget all tracks (new connection, video looped); new ids get ``prefix`` so they never collide."""
        self._tracks = []
        if prefix is not None:
            self.prefix = prefix

    @property
    def active(self) -> int:
        return len(self._tracks)

    def update(self, boxes: Iterable[_Box], t: float) -> list[TrackedBox]:
        """Match this frame's boxes to tracks; returns one ``TrackedBox`` per input box, in input order."""
        dets = list(boxes)
        self._tracks = [tr for tr in self._tracks if t - tr.last_t <= self.max_age_s]
        D = np.array([[b.x1, b.y1, b.x2, b.y2] for b in dets], np.float64).reshape(-1, 4)
        assigned: dict[int, _Track] = {}
        if len(dets) and self._tracks:
            P = np.stack([tr.predicted(t) for tr in self._tracks])
            iou = iou_matrix(P, D)
            cp = (P[:, None, 0:2] + P[:, None, 2:4]) / 2.0
            cd = (D[None, :, 0:2] + D[None, :, 2:4]) / 2.0
            h_p = np.maximum(P[:, 3] - P[:, 1], 1.0)
            h_d = np.maximum(D[:, 3] - D[:, 1], 1.0)
            dist = np.linalg.norm(cp - cd, axis=2) / np.maximum(h_p[:, None], h_d[None, :])
            ratio = h_d[None, :] / h_p[:, None]
            ok = ((iou >= self.iou_min) | (dist <= self.dist_max)) & (ratio > 0.5) & (ratio < 2.0)
            cost = np.where(ok, (1.0 - iou) + dist, 1e6)
            rows, cols = linear_sum_assignment(cost)
            for r, c in zip(rows, cols):
                if ok[r, c]:
                    assigned[int(c)] = self._tracks[int(r)]
        out: list[TrackedBox] = []
        for j, b in enumerate(dets):
            box = D[j]
            tr = assigned.get(j)
            if tr is None:
                tr = _Track(num=next(self._ids), box=box, score=float(b.score), first_t=t, last_t=t)
                self._tracks.append(tr)
            else:
                dt = t - tr.last_t
                if dt > 1e-3:
                    v = (_centre(box) - _centre(tr.box)) / dt
                    v = 0.5 * tr.velocity + 0.5 * v if tr.hits > 1 else v
                    vmax = 3.0 * max(box[3] - box[1], 1.0)  # nobody crosses more than ~3 body heights a second
                    speed = float(np.linalg.norm(v))
                    tr.velocity = v * (vmax / speed) if speed > vmax else v
                tr.box, tr.score, tr.last_t = box, float(b.score), t
                tr.hits += 1
            out.append(TrackedBox(f"{self.prefix}{tr.num}", float(box[0]), float(box[1]), float(box[2]),
                                  float(box[3]), float(b.score), tr.hits >= self.min_hits, tr.hits))
        return out
