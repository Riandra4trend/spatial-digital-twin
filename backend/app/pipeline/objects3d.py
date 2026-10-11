"""Objects as oriented 3D boxes with class, width × depth × height and confidence (DT-FR-12).

Geometry first: points that are not floor, ceiling, walls or columns are segmented on a 4 cm height map
(connected components, watershed split of touching furniture). Each segment's oriented box is measured from its
points in the box frame (1st–99th percentile), so sizes are not limited by the grid. Instance masks from the
segmenter (RF-DETR-Seg) are lifted to 3D with the depth maps and vote for each segment's class; segments without
votes get a size-based class and a low confidence so the reviewer checks them.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from scipy import ndimage

from ..ai.labels import heuristic_label
from ..schemas.layout import new_id
from .align import Alignment
from .geometry3d import backproject
from .masking import FrameDetections
from .reconstruction.base import View
from .structure import StructureResult

CELL = 0.04


@dataclass
class DetectedObject:
    key: str
    category: str
    label: str | None
    center: tuple[float, float]
    elevation: float
    size: tuple[float, float, float]
    rotation: float
    shape: str
    confidence: float
    size_confidence: float
    source: str
    points: np.ndarray = field(repr=False, default_factory=lambda: np.zeros((0, 3)))
    color: str = "#b0bec5"
    votes: dict[str, Any] = field(default_factory=dict)


def _segments(mask: np.ndarray) -> np.ndarray:
    import cv2

    lab, n = ndimage.label(mask, structure=np.ones((3, 3)))
    out = np.zeros_like(lab)
    nxt = 1
    for k in range(1, n + 1):
        comp = lab == k
        area = comp.sum() * CELL * CELL
        cells = np.argwhere(comp).astype(np.float32)
        (_, _), (rw, rh), _ = cv2.minAreaRect(cells[:, ::-1]) if len(cells) >= 3 else ((0, 0), (1, 1), 0)
        boxlike = comp.sum() / max((rw + 1) * (rh + 1), 1) >= 0.8
        if area < 0.6 or boxlike:
            out[comp] = nxt  # one solid box (counter, banquet table) is never split
            nxt += 1
            continue
        dt = cv2.distanceTransform(comp.astype(np.uint8), cv2.DIST_L2, 5) * CELL
        peaks = (dt == ndimage.maximum_filter(dt, size=int(0.3 / CELL) | 1)) & (dt >= 0.12)
        markers, nm = ndimage.label(peaks)
        if nm <= 1:
            out[comp] = nxt
            nxt += 1
            continue
        try:
            from skimage.segmentation import watershed

            ws = watershed(-dt, markers, mask=comp)
        except ImportError:
            out[comp] = nxt
            nxt += 1
            continue
        ws = _merge_without_neck(ws, comp, dt)
        for lbl in np.unique(ws[comp]):
            if lbl == 0:
                continue
            out[ws == lbl] = nxt
            nxt += 1
    return out


def _merge_without_neck(ws: np.ndarray, comp: np.ndarray, dt: np.ndarray) -> np.ndarray:
    """Merge neighbouring watershed regions whose shared boundary is about as wide as the regions themselves
    (no constriction between them, so they are one object)."""
    changed = True
    while changed:
        changed = False
        labels = [int(v) for v in np.unique(ws[comp]) if v > 0]
        width = {lb: 2 * float(dt[ws == lb].max()) for lb in labels}
        for lb in labels:
            region = ws == lb
            ring = ndimage.binary_dilation(region, np.ones((3, 3))) & ~region & comp
            neigh, counts = np.unique(ws[ring], return_counts=True)
            for nb, cnt in zip(neigh.tolist(), counts.tolist()):
                if nb <= 0 or nb == lb:
                    continue
                boundary = cnt * CELL * 0.9  # one-cell-thick ring along the shared edge (minus corner cells)
                if boundary >= 0.75 * min(width[lb], width.get(nb, 0.0)):
                    ws[ws == nb] = lb
                    changed = True
                    break
            if changed:
                break
    return ws


def _obb(xy: np.ndarray, fixed_rot: float | None = None) -> tuple[float, float, float, float, float]:
    """(cx, cy, w, d, rotation) from points; axis-snapped when within 8° of the room axes."""
    import cv2

    if fixed_rot is None:
        (_, _), (_, _), ang = cv2.minAreaRect(xy.astype(np.float32))
        rot = math.radians(ang)
        snap = round(rot / (math.pi / 2)) * (math.pi / 2)
        if abs(rot - snap) < math.radians(8):
            rot = snap
    else:
        rot = fixed_rot
    rot = (rot + math.pi / 4) % (math.pi / 2) - math.pi / 4  # (-45°, 45°]
    c, s = math.cos(rot), math.sin(rot)
    local = xy @ np.array([[c, -s], [s, c]])  # rotate by -rot
    lo, hi = np.percentile(local, 0.3, axis=0), np.percentile(local, 99.7, axis=0)
    w, d = hi - lo
    mid = (lo + hi) / 2
    cx, cy = mid[0] * c - mid[1] * s, mid[0] * s + mid[1] * c
    return float(cx), float(cy), float(max(w, 0.05)), float(max(d, 0.05)), rot


def _lift_votes(views: list[View], dets: dict[int, FrameDetections], align: Alignment, labels: np.ndarray,
                lo: np.ndarray) -> dict[int, list[tuple[str, str, float, int]]]:
    """For every segment, (category, label, score, view) votes from detector masks lifted to 3D."""
    import cv2

    votes: dict[int, list[tuple[str, str, float, int]]] = {}
    for vi, v in enumerate(views):
        fd = dets.get(v.kf.idx)
        if fd is None or not fd.objects or v.depth is None:
            continue
        h, w = v.depth.shape
        for det in fd.objects:
            if det.mask is None:
                continue
            m = cv2.resize(det.mask.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST).astype(bool)
            if v.valid is not None:
                m &= v.valid
            if m.sum() < 30:
                continue
            P, _ = backproject(v.depth, v.K, v.T_wc, step=1, mask=m)
            if len(P) > 4000:
                P = P[np.random.default_rng(vi).choice(len(P), 4000, replace=False)]
            Q = align.apply(P)
            idx = np.floor((Q[:, :2] - lo) / CELL).astype(int)
            ok = (idx[:, 0] >= 0) & (idx[:, 0] < labels.shape[1]) & (idx[:, 1] >= 0) & (idx[:, 1] < labels.shape[0])
            seg = labels[idx[ok, 1], idx[ok, 0]]
            seg = seg[seg > 0]
            if len(seg) < 20:
                continue
            vals, counts = np.unique(seg, return_counts=True)
            k = int(np.argmax(counts))
            if counts[k] / len(Q) >= 0.25:
                votes.setdefault(int(vals[k]), []).append((det.category, det.label, det.score, vi))
    return votes


def _wall_surface_mask(P: np.ndarray, N: np.ndarray, poly: np.ndarray, dist: float = 0.07) -> np.ndarray:
    """Points lying on a wall face: close to an outline edge with a normal parallel to that edge's normal.
    Furniture touching the wall (counter tops, shelf fronts) keeps its points."""
    out = np.zeros(len(P), bool)
    n = len(poly)
    best = np.full(len(P), np.inf)
    best_nrm = np.zeros((len(P), 2))
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        d = b - a
        L2 = float(d @ d)
        if L2 < 1e-9:
            continue
        t = np.clip(((P[:, :2] - a) @ d) / L2, 0.0, 1.0)
        q = a + t[:, None] * d
        dd = np.linalg.norm(P[:, :2] - q, axis=1)
        closer = dd < best
        best[closer] = dd[closer]
        best_nrm[closer] = np.array([-d[1], d[0]]) / math.sqrt(L2)
    near = best < dist
    out[near] = np.abs(np.einsum("ij,ij->i", N[near, :2], best_nrm[near])) > 0.8
    return out | (best < 0.02)


def merge_runs(objs: list["DetectedObject"], structure_poly: np.ndarray, gap: float = 0.12) -> list["DetectedObject"]:
    """Join fragments of one continuous fixture (a counter or shelf run split by scan holes): same class, same
    height and depth, aligned on one line, touching end to end. Separate items with a real gap stay apart."""
    def frame(o: DetectedObject) -> tuple[np.ndarray, np.ndarray]:
        c, s = math.cos(o.rotation), math.sin(o.rotation)
        return np.array([c, s]), np.array([-s, c])

    changed = True
    while changed:
        changed = False
        for i in range(len(objs)):
            for j in range(i + 1, len(objs)):
                a, b = objs[i], objs[j]
                if a.category != b.category or abs(a.size[2] - b.size[2]) > 0.03 or abs(a.elevation - b.elevation) > 0.05:
                    continue
                if abs(math.remainder(a.rotation - b.rotation, math.pi / 2)) > math.radians(3):
                    continue
                u, v = frame(a)
                delta = np.subtract(b.center, a.center)
                for along, across, wa, wb, da, db in ((u, v, a.size[0], _ext(b, u), a.size[1], _ext(b, v)),
                                                      (v, u, a.size[1], _ext(b, v), a.size[0], _ext(b, u))):
                    off = abs(float(delta @ across))
                    dist = abs(float(delta @ along)) - (wa + wb) / 2
                    if off < 0.04 and abs(da - db) < 0.05 and -0.05 <= dist <= gap:
                        pts = np.vstack([a.points, b.points])
                        cx, cy, w, d, rot = _obb(pts[:, :2])
                        cx, cy, w, d = _snap_to_walls(cx, cy, w, d, rot, structure_poly)
                        objs[i] = DetectedObject(
                            key=a.key, category=a.category, label=a.label, center=(cx, cy), elevation=a.elevation,
                            size=(round(w, 3), round(d, 3), round(max(a.size[2], b.size[2]), 3)), rotation=rot,
                            shape="box", confidence=max(a.confidence, b.confidence),
                            size_confidence=round(min(a.size_confidence, b.size_confidence), 3), source=a.source,
                            points=pts, color=a.color, votes={**a.votes, "merged": True})
                        objs.pop(j)
                        changed = True
                        break
                if changed:
                    break
            if changed:
                break
    return objs


def _wall_direction(cx: float, cy: float, reach: float, rot: float, poly: np.ndarray,
                    max_dev_deg: float = 25.0) -> float | None:
    """Direction (mod 90°, in (-45°, 45°]) of the nearest wall within ``reach`` if ``rot`` is close to it."""
    best, best_d = None, reach
    n = len(poly)
    for i in range(n):
        a, b = np.asarray(poly[i], float), np.asarray(poly[(i + 1) % n], float)
        e = b - a
        L2 = float(e @ e)
        if L2 < 1e-9:
            continue
        t = float(np.clip(((np.array([cx, cy]) - a) @ e) / L2, 0, 1))
        dist = float(np.linalg.norm(np.array([cx, cy]) - (a + t * e)))
        if dist < best_d:
            best, best_d = math.atan2(e[1], e[0]), dist
    if best is None:
        return None
    wall = (best + math.pi / 4) % (math.pi / 2) - math.pi / 4
    if abs(math.degrees(math.remainder(rot - wall, math.pi / 2))) > max_dev_deg:
        return None
    return wall


def _ext(o: "DetectedObject", axis: np.ndarray) -> float:
    """Extent of an object's box along a unit axis."""
    c, s = math.cos(o.rotation), math.sin(o.rotation)
    return abs(o.size[0] * float(np.dot([c, s], axis))) + abs(o.size[1] * float(np.dot([-s, c], axis)))


def _snap_to_walls(cx: float, cy: float, w: float, d: float, rot: float, poly: np.ndarray,
                   reach: float = 0.10) -> tuple[float, float, float, float]:
    """Furniture whose back is within ``reach`` of a parallel wall stands against it: the hidden back side is
    extended to the wall face (the camera can never see behind a counter or shelf)."""
    from shapely.geometry import LineString, Point

    c, s = math.cos(rot), math.sin(rot)
    axes = [(np.array([c, s]), w, 0), (np.array([-s, c]), d, 1)]
    n = len(poly)
    for direction, ext, which in axes:
        for sign in (1.0, -1.0):
            nrm = direction * sign
            face = np.array([cx, cy]) + nrm * ext / 2
            best = None
            for i in range(n):
                a, b = poly[i], poly[(i + 1) % n]
                e = (b - a) / max(np.linalg.norm(b - a), 1e-9)
                if abs(float(np.dot(e, nrm))) > 0.1:
                    continue  # wall not parallel to this box side
                dist = LineString([a, b]).distance(Point(face))
                gap = float(np.dot(a - face, nrm))
                if 0.0 < gap <= reach and dist <= reach + 1e-6 and (best is None or gap < best):
                    best = gap
            if best is not None:
                ext += best
                cx, cy = cx + nrm[0] * best / 2, cy + nrm[1] * best / 2
                if which == 0:
                    w = ext
                else:
                    d = ext
                axes[which] = (direction, ext, which)
    return cx, cy, w, d


def extract_objects(P: np.ndarray, C: np.ndarray, N: np.ndarray, structure: StructureResult, views: list[View],
                    dets: dict[int, FrameDetections], align: Alignment) -> list[DetectedObject]:
    import shapely

    H = structure.ceiling_height
    room = shapely.Polygon(structure.polygon)
    if room.is_empty:
        return []
    shapely.prepare(room)
    z = P[:, 2]
    keep = (z > 0.04) & (z < H - 0.25)
    keep &= shapely.contains_xy(room, P[:, 0], P[:, 1])
    keep &= ~_wall_surface_mask(P, N, structure.polygon)
    for col in structure.columns:
        keep &= np.hypot(P[:, 0] - col.center[0], P[:, 1] - col.center[1]) > max(col.size) / 2 + 0.06
    Q, QC = P[keep], C[keep] if len(C) == len(P) else np.zeros((keep.sum(), 3), np.uint8)
    if len(Q) < 50:
        return []
    lo = Q[:, :2].min(0) - CELL
    shape = (int((Q[:, 1].max() - lo[1]) / CELL) + 2, int((Q[:, 0].max() - lo[0]) / CELL) + 2)
    idx = np.floor((Q[:, :2] - lo) / CELL).astype(int)
    count = np.zeros(shape, np.int32)
    np.add.at(count, (idx[:, 1], idx[:, 0]), 1)
    import cv2

    occ = cv2.morphologyEx((count >= 2).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    labels = _segments(occ.astype(bool))
    seg_of_point = labels[idx[:, 1], idx[:, 0]]
    votes = _lift_votes(views, dets, align, labels, lo)
    out: list[DetectedObject] = []
    for k in range(1, int(labels.max()) + 1):
        sel = seg_of_point == k
        n = int(sel.sum())
        if n < 30:
            continue
        pts = Q[sel]
        zs = pts[:, 2]
        top = float(np.percentile(zs, 98))
        bottom = float(np.percentile(zs, 2))
        if top < 0.12:
            continue
        cx, cy, w, d, rot = _obb(pts[:, :2])
        if w * d < 0.03:
            continue
        wall_rot = _wall_direction(cx, cy, max(w, d) / 2 + 0.2, rot, structure.polygon)
        if wall_rot is not None and abs(math.remainder(rot - wall_rot, math.pi / 2)) > 1e-6:
            cx, cy, w, d, rot = _obb(pts[:, :2], fixed_rot=wall_rot)  # furniture against a wall follows it
        cx, cy, w, d = _snap_to_walls(cx, cy, w, d, rot, structure.polygon)
        elevation = bottom if bottom > 0.3 else 0.0
        h = max(top - elevation, 0.05)
        cells = int((labels == k).sum())
        fill = cells * CELL * CELL / max(w * d, 1e-6)
        round_shape = 0.66 <= fill <= 0.88 and abs(w - d) / max(w, d) < 0.15
        v = votes.get(k, [])
        if v:
            agg: dict[str, float] = {}
            for cat, _, score, _ in v:
                agg[cat] = agg.get(cat, 0.0) + score
            cat = max(agg, key=agg.get)
            label = next(lbl for c, lbl, _, _ in v if c == cat)
            n_views = len({vi for c, _, _, vi in v if c == cat})
            mean_score = float(np.mean([s for c, _, s, _ in v if c == cat]))
            conf = 0.55 + 0.4 * min(1.0, n_views / 4) * mean_score
            source = "segmenter+geometry"
        else:
            guess = heuristic_label((w, d, h))
            cat, label, conf, source = guess["category"], guess["label"], guess["confidence"], "geometry"
        support = min(1.0, n / 400.0)
        size_conf = float(np.clip(0.35 + 0.45 * support + 0.2 * min(fill, 1.0), 0.2, 0.95))
        med = np.median(QC[sel], axis=0).astype(int) if len(QC) else np.array([176, 190, 197])
        color = "#{:02x}{:02x}{:02x}".format(int(med[2]), int(med[1]), int(med[0]))
        out.append(DetectedObject(key=new_id("obj"), category=cat, label=label, center=(cx, cy), elevation=elevation,
                                  size=(round(w, 3), round(d, 3), round(h, 3)), rotation=rot,
                                  shape="round" if round_shape else "box", confidence=round(float(conf), 3),
                                  size_confidence=round(size_conf, 3), source=source, points=pts, color=color,
                                  votes={"views": len(v), "detector": bool(v)}))
    return merge_runs(out, structure.polygon)
