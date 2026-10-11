"""Architecture from a plan-aligned point cloud (DT-FR-11): floor outline, walls, ceiling height, doors,
windows, columns, partitions and stairs → an editable architecture layer.

Approach (no learned model needed, explainable):
1. Points on vertical surfaces in a high band (above furniture, below the ceiling) are projected to a 2 cm grid.
   Door headers sit in that band, so closed rooms form a closed outline.
2. Free space is flood-filled from the camera path; if it leaks (open storefront / missing wall), the outline
   falls back to the observed floor.
3. The outline is simplified, snapped to the Manhattan axes, and every edge is moved to the median position of
   its wall points (sub-centimetre accuracy, independent of the grid).
4. Per wall, wall-point density in height bands (low / mid / header) reveals doors (gap with header), openings
   and glass (gap through all bands) and windows (sill below, gap above).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from scipy import ndimage
from shapely.geometry import Polygon

from ..schemas.layout import Column, Opening, Room, Stair, Wall, new_id
from .bundle import PipelineError

CELL = 0.02


@dataclass
class StructureResult:
    room: Room
    walls: list[Wall]
    openings: list[Opening]
    columns: list[Column]
    stairs: list[Stair]
    ceiling_height: float
    ceiling_measured: bool
    confidence: float
    diagnostics: dict[str, Any] = field(default_factory=dict)
    polygon: np.ndarray | None = None  # interior outline (N, 2), counter-clockwise


def _grid(xy: np.ndarray, lo: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    idx = np.floor((xy - lo) / CELL).astype(int)
    ok = (idx[:, 0] >= 0) & (idx[:, 0] < shape[1]) & (idx[:, 1] >= 0) & (idx[:, 1] < shape[0])
    g = np.zeros(shape, np.int32)
    np.add.at(g, (idx[ok, 1], idx[ok, 0]), 1)
    return g


def _disk(r_cells: int) -> np.ndarray:
    y, x = np.ogrid[-r_cells:r_cells + 1, -r_cells:r_cells + 1]
    return (x * x + y * y <= r_cells * r_cells).astype(np.uint8)


def _line_intersection(p1, d1, p2, d2) -> np.ndarray | None:
    A = np.array([d1, -d2]).T
    if abs(np.linalg.det(A)) < 1e-9:
        return None
    t = np.linalg.solve(A, np.asarray(p2) - np.asarray(p1))
    return np.asarray(p1) + t[0] * np.asarray(d1)


def regularize(poly: np.ndarray, angle_tol_deg: float = 12.0, merge_offset: float = 0.08,
               min_edge: float = 0.08) -> np.ndarray:
    """Snap near-axis edges to the axes, merge collinear runs, and rebuild the corners."""
    n = len(poly)
    lines = []  # (point, direction, length)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        v = b - a
        L = float(np.linalg.norm(v))
        if L < 1e-6:
            continue
        ang = math.degrees(math.atan2(v[1], v[0]))
        snapped = round(ang / 90.0) * 90.0
        if abs(ang - snapped) <= angle_tol_deg:
            ang = snapped
        d = np.array([math.cos(math.radians(ang)), math.sin(math.radians(ang))])
        mid = (a + b) / 2
        lines.append([mid, d, L])
    merged: list[list] = []
    for ln in lines:
        if merged:
            p, d, L = merged[-1]
            if abs(abs(float(np.dot(d, ln[1]))) - 1) < 1e-6:
                nrm = np.array([-d[1], d[0]])
                if abs(float(np.dot(ln[0] - p, nrm))) < merge_offset:
                    w = L + ln[2]
                    merged[-1] = [(p * L + ln[0] * ln[2]) / w, d, w]
                    continue
        merged.append(ln)
    if len(merged) > 2:
        p, d, L = merged[0]
        q, e, M = merged[-1]
        if abs(abs(float(np.dot(d, e))) - 1) < 1e-6 and abs(float(np.dot(q - p, np.array([-d[1], d[0]])))) < merge_offset:
            w = L + M
            merged[0] = [(p * L + q * M) / w, d, w]
            merged.pop()
    # parallel neighbours (a step in the wall): insert a perpendicular connector between them
    with_jogs: list[list] = []
    m = len(merged)
    for i in range(m):
        p1, d1, L1 = merged[i - 1]
        p2, d2, L2 = merged[i]
        if abs(abs(float(np.dot(d1, d2))) - 1) < 1e-6:
            end1 = p1 + d1 * (L1 / 2)
            start2 = p2 - d2 * (L2 / 2)
            with_jogs.append([(end1 + start2) / 2, np.array([-d1[1], d1[0]]), 0.0])
        with_jogs.append(merged[i])
    merged = with_jogs
    pts = []
    m = len(merged)
    for i in range(m):
        p1, d1, _ = merged[i - 1]
        p2, d2, _ = merged[i]
        x = _line_intersection(p1, d1, p2, d2)
        if x is not None:
            pts.append(x)
    out = [pts[0]]
    for q in pts[1:]:
        if np.linalg.norm(q - out[-1]) >= min_edge:
            out.append(q)
    if len(out) > 3 and np.linalg.norm(out[0] - out[-1]) < min_edge:
        out.pop()
    return np.array(out)


def _refine_edges(poly: np.ndarray, wall_xy: np.ndarray, band: float = 0.15) -> np.ndarray:
    """Move every edge to the median offset of the wall points that lie on it."""
    n = len(poly)
    lines = []
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        d = (b - a) / np.linalg.norm(b - a)
        nrm = np.array([-d[1], d[0]])
        rel = wall_xy - a
        s = rel @ d
        o = rel @ nrm
        L = float(np.linalg.norm(b - a))
        sel = (s > 0.1 * L) & (s < 0.9 * L) & (np.abs(o) < band)
        shift = float(np.median(o[sel])) if sel.sum() >= 30 else 0.0
        lines.append((a + nrm * shift, d))
    out = []
    for i in range(n):
        x = _line_intersection(lines[i - 1][0], lines[i - 1][1], lines[i][0], lines[i][1])
        out.append(x if x is not None else poly[i])
    return np.array(out)


def _wall_rectangle(Pb: np.ndarray, Nb: np.ndarray, cams_xy: np.ndarray,
                    Pv: np.ndarray | None = None) -> tuple[float, float, float, float] | None:
    """Bounding walls around the camera path: per side, the nearest strong axis-aligned wall line beyond the
    path's extent. Rooms are axis-aligned after Manhattan alignment, and L-shaped rooms keep all wings because
    the technician walks into each of them. Walls of other rooms seen through doorways lie farther out."""
    if len(cams_xy) < 3 or len(Pb) < 200:
        return None
    Pv = Pb if Pv is None else Pv  # all wall-like points, used to measure how long a candidate wall is
    cmin, cmax = cams_xy.min(0), cams_xy.max(0)
    out = []
    for axis in (0, 1):
        sel = np.abs(Nb[:, axis]) > 0.75            # wall faces perpendicular to this axis
        coord = Pb[sel, axis]
        if len(coord) < 40:
            return None
        bins = np.arange(coord.min() - 0.05, coord.max() + 0.1, 0.05)
        hist, edges = np.histogram(coord, bins=bins)
        centres = (edges[:-1] + edges[1:]) / 2
        span = max(float(cmax[1 - axis] - cmin[1 - axis]) + 1.0, 1.0)

        def pick(mask: np.ndarray, nearest_high: bool) -> float | None:
            idx = np.flatnonzero(mask & (hist >= 10))
            if len(idx) == 0:
                return None
            strong = idx[hist[idx] >= 0.3 * hist[idx].max()]
            for i in (sorted(strong, reverse=nearest_high)):
                c = centres[i]
                near = np.abs(Pv[:, axis] - c) < 0.1
                if near.sum() < 10:
                    continue
                other = Pv[near, 1 - axis]
                if float(np.percentile(other, 98) - np.percentile(other, 2)) >= 0.25 * span:
                    m = np.abs(coord - c) < 0.08
                    return float(np.median(coord[m])) if m.any() else float(c)
            return None

        lo_c = pick(centres < cmin[axis] - 0.2, nearest_high=True)
        hi_c = pick(centres > cmax[axis] + 0.2, nearest_high=False)
        if lo_c is None or hi_c is None:
            return None
        out.append((lo_c, hi_c))
    (x0, x1), (y0, y1) = out
    return x0, x1, y0, y1


def _room_mask(P: np.ndarray, N: np.ndarray, cams_xy: np.ndarray, H: float) -> tuple[np.ndarray, np.ndarray, str]:
    import cv2

    z = P[:, 2]
    vertical = np.abs(N[:, 2]) < 0.3
    # top of the walls: above shelves and fridges (which would notch the outline), still including door headers
    band = vertical & (z > max(1.0, 0.45 * H, H - 0.9)) & (z < H - 0.1)
    if band.sum() < 500:
        band = vertical & (z > max(1.0, 0.45 * H)) & (z < H - 0.12)
    if band.sum() < 500:
        band = vertical & (z > 0.3) & (z < H - 0.1)
    lo = P[:, :2].min(0) - 0.6
    hi = P[:, :2].max(0) + 0.6
    shape = (int(math.ceil((hi[1] - lo[1]) / CELL)) + 1, int(math.ceil((hi[0] - lo[0]) / CELL)) + 1)
    if shape[0] * shape[1] > 60_000_000:
        raise PipelineError("the scanned area is too large for one room (> 2.4 ha)")
    occ = (_grid(P[band, :2], lo, shape) >= 2).astype(np.uint8)
    occ = cv2.morphologyEx(occ, cv2.MORPH_CLOSE, _disk(5))
    barrier = cv2.morphologyEx(occ, cv2.MORPH_CLOSE, _disk(15))
    free = (barrier == 0)
    labels, _ = ndimage.label(free)
    cam_idx = np.floor((cams_xy - lo) / CELL).astype(int)
    seeds = {int(labels[r, c]) for c, r in cam_idx if 0 <= r < shape[0] and 0 <= c < shape[1] and labels[r, c] > 0}
    method = "walls"
    room = np.isin(labels, list(seeds)) if seeds else np.zeros(shape, bool)
    leak = room[0, :].any() or room[-1, :].any() or room[:, 0].any() or room[:, -1].any()
    rect = _wall_rectangle(P[band], N[band], cams_xy, P[vertical & (z > 0.3) & (z < H - 0.1)])
    if rect is not None:
        # clip what escaped through doorways whose header was never seen (and open storefronts)
        x0, x1, y0, y1 = rect
        c0, c1 = int((x0 - lo[0]) / CELL), int(math.ceil((x1 - lo[0]) / CELL))
        r0, r1 = int((y0 - lo[1]) / CELL), int(math.ceil((y1 - lo[1]) / CELL))
        clip = np.zeros(shape, bool)
        clip[max(r0, 0):max(r1, 0), max(c0, 0):max(c1, 0)] = True
        if leak or room.sum() < 0.5 * clip.sum():
            room = clip  # noisy or open walls: trust the bounding wall lines
            method = "wall_lines"
            leak = False
        elif room.sum() > 1.15 * (room & clip).sum():
            room &= clip
            method = "walls_clipped"
    if leak or room.sum() * CELL * CELL < 2.0:
        floor = (np.abs(N[:, 2]) > 0.85) & (np.abs(z) < 0.05)
        fo = (_grid(P[floor, :2], lo, shape) >= 1).astype(np.uint8)
        fo = cv2.morphologyEx(fo, cv2.MORPH_CLOSE, _disk(12))
        fo = ndimage.binary_fill_holes(fo).astype(np.uint8)
        lab, n = ndimage.label(fo)
        if n == 0:
            raise PipelineError("could not find the room outline", "Scan the walls and floor more completely.")
        keep = {int(lab[r, c]) for c, r in cam_idx if 0 <= r < shape[0] and 0 <= c < shape[1] and lab[r, c] > 0}
        if not keep:
            sizes = ndimage.sum(fo, lab, range(1, n + 1))
            keep = {int(np.argmax(sizes)) + 1}
        room = np.isin(lab, list(keep))
        method = "floor"
    room = ndimage.binary_fill_holes(cv2.morphologyEx(room.astype(np.uint8), cv2.MORPH_OPEN, _disk(4))).astype(bool)
    return room, lo, method


def _profile_openings(wall: Wall, face_a: np.ndarray, face_b: np.ndarray, P: np.ndarray, N: np.ndarray, H: float,
                      inward: np.ndarray) -> list[Opening]:
    """Gap analysis along one wall face (interior face from face_a to face_b)."""
    d = face_b - face_a
    L = float(np.linalg.norm(d))
    if L < 0.8:
        return []
    d /= L
    rel = P[:, :2] - face_a
    s = rel @ d
    o = rel @ inward  # positive = inside the room
    z = P[:, 2]
    on_wall = (np.abs(o) < 0.10) & (s >= 0) & (s <= L) & (np.abs(N[:, 2]) < 0.5)
    beyond = (o < -0.25) & (s >= 0) & (s <= L)
    bins = max(int(L / 0.05), 1)
    edges = np.linspace(0, L, bins + 1)

    def hist(mask: np.ndarray, z0: float, z1: float) -> np.ndarray:
        sel = mask & (z >= z0) & (z < z1)
        return np.histogram(s[sel], bins=edges)[0].astype(float)

    low, mid = hist(on_wall, 0.15, 0.9), hist(on_wall, 1.0, 1.9)
    high = hist(on_wall, 2.15, max(H - 0.1, 2.2)) if H > 2.35 else np.zeros(bins)
    seen_beyond = hist(beyond, 0.3, 1.9)
    front = (o > 0.12) & (o < 1.2) & (s >= 0) & (s <= L)
    occluder = hist(front, 0.3, 1.9)
    wall_s = np.sort(s[on_wall & (z >= 0.15) & (z < 1.9)])

    def refine(a: int, b: int) -> tuple[float, float]:
        """Gap edges from the nearest wall points on either side (sub-bin accuracy)."""
        s0, s1 = edges[a], edges[b]
        left = wall_s[(wall_s <= s0 + 0.05) & (wall_s >= s0 - 0.15)]
        right = wall_s[(wall_s >= s1 - 0.05) & (wall_s <= s1 + 0.15)]
        return (float(left.max()) if len(left) else s0), (float(right.min()) if len(right) else s1)
    ref = lambda h: max(float(np.median(h[h > 0])) if (h > 0).any() else 0.0, 1.0)  # noqa: E731
    lo_empty = low < 0.15 * ref(low)
    mid_empty = mid < 0.15 * ref(mid)
    hi_present = high >= 0.3 * ref(high)
    out: list[Opening] = []

    def runs(mask: np.ndarray) -> list[tuple[int, int]]:
        res, start = [], None
        for i, v in enumerate(mask.tolist() + [False]):
            if v and start is None:
                start = i
            elif not v and start is not None:
                res.append((start, i))
                start = None
        return res

    for a, b in runs(lo_empty & mid_empty):
        g0, g1 = refine(a, b)
        width = g1 - g0
        if not 0.6 <= width <= 3.2:
            continue
        header = hi_present[a:b].mean() > 0.5 if H > 2.35 else False
        through = seen_beyond[a:b].sum() > 5
        occluded = (occluder[a:b] > 0).mean() > 0.3
        if occluded and not through:
            continue  # furniture in front hid the wall: not an opening
        centre = (g0 + g1) / 2
        if header:
            kind, conf = "door", 0.7 + (0.2 if through else 0.0)
        elif width <= 2.6:
            kind, conf = "opening", 0.45 + (0.25 if through else 0.0)
        else:
            continue
        out.append(Opening(id=new_id("open"), wall_id=wall.id, kind=kind, offset=centre, width=round(width, 3),
                           height=2.1 if kind == "door" else min(H, 2.4), sill=0.0, source="detected",
                           confidence=round(conf, 2), swing="in" if kind == "door" else "none"))
    for a, b in runs((~lo_empty) & mid_empty):
        mid_s = np.sort(s[on_wall & (z >= 1.0) & (z < 1.9)])
        g0, g1 = edges[a], edges[b]
        left = mid_s[(mid_s <= g0 + 0.05) & (mid_s >= g0 - 0.15)]
        right = mid_s[(mid_s >= g1 - 0.05) & (mid_s <= g1 + 0.15)]
        g0 = float(left.max()) if len(left) else g0
        g1 = float(right.min()) if len(right) else g1
        width = g1 - g0
        if not 0.4 <= width <= 4.0:
            continue
        through = seen_beyond[a:b].sum() > 5
        if (occluder[a:b] > 0).mean() > 0.3 and not through:
            continue
        sel = on_wall & (s >= g0) & (s <= g1) & (z < 1.2)
        sill = float(np.percentile(z[sel], 99.5)) if sel.sum() > 10 else 0.9
        centre = (g0 + g1) / 2
        out.append(Opening(id=new_id("open"), wall_id=wall.id, kind="window", offset=centre, width=round(width, 3),
                           height=round(min(1.8, max(H - sill - 0.3, 0.5)), 2), sill=round(sill, 2),
                           source="detected", confidence=0.55 + (0.2 if through else 0.0), swing="none"))
    return out


def _columns_and_partitions(P: np.ndarray, N: np.ndarray, room_poly: Polygon, H: float) -> tuple[list[Column], list[Wall]]:
    import cv2

    z = P[:, 2]
    vertical = np.abs(N[:, 2]) < 0.3
    inner = room_poly.buffer(-0.25)
    if inner.is_empty:
        return [], []
    import shapely

    shapely.prepare(inner)
    tall = vertical & (z > 0.2) & (z < H - 0.1)
    xy = P[tall, :2]
    if len(xy) == 0:
        return [], []
    ins = shapely.contains_xy(inner, xy[:, 0], xy[:, 1])
    xy, zz = xy[ins], z[tall][ins]
    if len(xy) < 50:
        return [], []
    lo = xy.min(0) - 0.1
    shape = (int((xy[:, 1].max() - lo[1]) / CELL) + 3, int((xy[:, 0].max() - lo[0]) / CELL) + 3)
    occ = (_grid(xy, lo, shape) >= 2).astype(np.uint8)
    occ = cv2.morphologyEx(occ, cv2.MORPH_CLOSE, _disk(3))
    lab, n = ndimage.label(occ)
    cols, parts = [], []
    idx = np.floor((xy - lo) / CELL).astype(int)
    pl = lab[idx[:, 1], idx[:, 0]]
    for k in range(1, n + 1):
        cells = np.argwhere(lab == k)
        if len(cells) < 20:
            continue
        pts = (cells[:, ::-1] + 0.5) * CELL + lo
        (cx, cy), (w, h), ang = cv2.minAreaRect(pts.astype(np.float32))
        zk = zz[pl == k]
        if len(zk) < 30:
            continue
        span = float(np.percentile(zk, 97) - np.percentile(zk, 3))
        long_, short = max(w, h), min(w, h)
        if span > 0.7 * H and 0.15 <= short <= 1.2 and long_ <= 1.5:
            fill = len(cells) * CELL * CELL / max(w * h, 1e-6)
            cols.append(Column(id=new_id("col"), center=(float(cx), float(cy)), size=(float(w), float(h)),
                               shape="round" if 0.6 < fill < 0.86 and long_ / short < 1.2 else "rect",
                               rotation=math.radians(ang), height=H, source="detected", confidence=0.6))
        elif span > 0.7 * H and long_ >= 1.0 and long_ / max(short, 1e-3) >= 4:
            a = math.radians(ang if w >= h else ang + 90)
            dx, dy = math.cos(a) * long_ / 2, math.sin(a) * long_ / 2
            parts.append(Wall(id=new_id("wall"), a=(cx - dx, cy - dy), b=(cx + dx, cy + dy),
                              thickness=float(min(max(short, 0.08), 0.3)), height=H, kind="partition",
                              source="detected", confidence=0.55))
    return cols, parts


def _stairs(P: np.ndarray, N: np.ndarray, room_poly: Polygon) -> list[Stair]:
    import cv2

    z = P[:, 2]
    flat = (np.abs(N[:, 2]) > 0.9) & (z > 0.1) & (z < 3.2)
    if flat.sum() < 200:
        return []
    xy = P[flat, :2]
    lo = xy.min(0) - 0.1
    cell = 0.05
    shape = (int((xy[:, 1].max() - lo[1]) / cell) + 3, int((xy[:, 0].max() - lo[0]) / cell) + 3)
    idx = np.floor((xy - lo) / cell).astype(int)
    occ = np.zeros(shape, np.uint8)
    occ[idx[:, 1], idx[:, 0]] = 1
    occ = cv2.morphologyEx(occ, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    lab, n = ndimage.label(occ)
    out = []
    zf = z[flat]
    pl = lab[idx[:, 1], idx[:, 0]]
    for k in range(1, n + 1):
        zk = zf[pl == k]
        if len(zk) < 100:
            continue
        hist, edges = np.histogram(zk, bins=np.arange(0.05, 3.3, 0.03))
        levels = [(edges[i] + edges[i + 1]) / 2 for i in range(1, len(hist) - 1)
                  if hist[i] >= hist[i - 1] and hist[i] >= hist[i + 1] and hist[i] > 0.03 * len(zk)]
        if len(levels) < 3:
            continue
        steps = np.diff(sorted(levels))
        if not (0.12 <= float(np.median(steps)) <= 0.23 and float(np.std(steps)) < 0.04):
            continue
        cells = np.argwhere(lab == k)
        pts = ((cells[:, ::-1] + 0.5) * cell + lo).astype(np.float32)
        box = cv2.boxPoints(cv2.minAreaRect(pts))
        poly = [(float(x), float(y)) for x, y in box]
        sel = pl == k
        lo_pt = xy[sel][zf[sel] < sorted(levels)[0] + 0.05].mean(0)
        hi_pt = xy[sel][zf[sel] > sorted(levels)[-1] - 0.05].mean(0)
        out.append(Stair(id=new_id("stair"), polygon=poly, direction=math.atan2(hi_pt[1] - lo_pt[1], hi_pt[0] - lo_pt[0]),
                         rise=float(max(levels)), steps=len(levels), source="detected", confidence=0.4))
    return out


def _ceiling_inside(P: np.ndarray, N: np.ndarray, room: Polygon, H: float) -> tuple[float, bool]:
    """Ceiling height from horizontal surfaces inside the outline only (ignores rooms seen through doorways)."""
    import shapely

    sel = (np.abs(N[:, 2]) > 0.85) & (P[:, 2] > 1.9)
    if sel.sum() < 100:
        return H, False
    inner = room.buffer(-0.2)
    if inner.is_empty:
        return H, False
    shapely.prepare(inner)
    q = P[sel]
    q = q[shapely.contains_xy(inner, q[:, 0], q[:, 1])]
    if len(q) < 100:
        return H, False
    hist, edges = np.histogram(q[:, 2], bins=np.arange(1.9, q[:, 2].max() + 0.04, 0.02))
    if hist.size == 0:
        return H, False
    k = int(np.argmax(hist))
    near = np.abs(q[:, 2] - (edges[k] + edges[k + 1]) / 2) < 0.04
    if near.sum() < 50:
        return H, False
    return float(np.median(q[near, 2])), True


def extract_structure(P: np.ndarray, N: np.ndarray, cams_xy: np.ndarray, ceiling_height: float | None,
                      default_thickness: float = 0.15) -> StructureResult:
    import cv2

    if len(P) < 2000:
        raise PipelineError("too few points to extract walls", "Record a longer walkthrough covering every wall.")
    measured = ceiling_height is not None and 2.0 <= ceiling_height <= 15
    z = P[:, 2]
    H = float(ceiling_height) if measured else float(np.clip(np.percentile(z[z > 0.3], 99), 2.2, 15))
    room, lo, method = _room_mask(P, N, cams_xy, H)
    contours, _ = cv2.findContours(room.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not contours:
        raise PipelineError("could not trace the room outline")
    c = max(contours, key=cv2.contourArea)
    approx = cv2.approxPolyDP(c, 0.05 / CELL, True).reshape(-1, 2).astype(float)
    poly = (approx + 0.5) * CELL + lo
    if Polygon(poly).area <= 0:
        raise PipelineError("degenerate room outline")
    if Polygon(poly).exterior.is_ccw is False:
        poly = poly[::-1]
    poly = regularize(poly)
    vertical = np.abs(N[:, 2]) < 0.3
    wall_xy = P[vertical & (z > 0.3) & (z < H - 0.1), :2]
    poly = _refine_edges(poly, wall_xy)
    poly = regularize(poly, angle_tol_deg=2.0)
    shp = Polygon(poly)
    if not shp.is_valid or shp.area < 2.0:
        raise PipelineError("the room outline is invalid", "Scan the full perimeter of the room.")
    if not shp.exterior.is_ccw:
        poly = poly[::-1]
    walls, openings = [], []
    t = default_thickness
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        d = (b - a) / np.linalg.norm(b - a)
        inward = np.array([-d[1], d[0]])  # CCW polygon: interior is on the left
        off = -inward * t / 2             # wall centre line lies outside the interior face
        rel = wall_xy - a
        s = rel @ d
        o = rel @ inward
        L = float(np.linalg.norm(b - a))
        support = float(((np.abs(o) < 0.06) & (s >= 0) & (s <= L)).sum()) / max(L / 0.02, 1)
        conf = float(np.clip(0.4 + 0.6 * min(support / 4.0, 1.0), 0.3, 0.98))
        w = Wall(id=new_id("wall"), a=tuple((a + off).round(4)), b=tuple((b + off).round(4)), thickness=t, height=H,
                 kind="wall", source="detected", confidence=round(conf, 2))
        walls.append(w)
        openings.extend(_profile_openings(w, a, b, P, N, H, inward))
    room_poly = Polygon(poly)
    H, refined = _ceiling_inside(P, N, room_poly, H)
    measured = measured or refined
    for w in walls:
        w.height = H
    cols, parts = _columns_and_partitions(P, N, room_poly, H)
    stairs = _stairs(P, N, room_poly)
    walls.extend(parts)
    # the opening closest to where the walkthrough started is most likely the main entrance
    doors = [op for op in openings if op.kind in ("door", "opening")]
    if doors and len(cams_xy):
        wmap = {w.id: w for w in walls}

        def centre(op: Opening) -> np.ndarray:
            w = wmap[op.wall_id]
            a, b = np.array(w.a), np.array(w.b)
            return a + (b - a) / np.linalg.norm(b - a) * op.offset

        main = min(doors, key=lambda op: float(np.linalg.norm(centre(op) - cams_xy[0])))
        main.is_entrance = True
        main.is_exit = True
    wall_conf = float(np.mean([w.confidence or 0.5 for w in walls[:n]])) if walls else 0.3
    conf = wall_conf * (1.0 if method == "walls" else 0.8) * (1.0 if measured else 0.85)
    room = Room(id=new_id("room"), name="Room", polygon=[(float(x), float(y)) for x, y in poly.round(4)],
                ceiling_height=H, source="detected", confidence=round(conf, 2))
    return StructureResult(room=room, walls=walls, openings=openings, columns=cols, stairs=stairs, ceiling_height=H,
                           ceiling_measured=measured, confidence=conf, polygon=poly,
                           diagnostics={"outline_from": method, "vertices": len(poly), "wall_points": int(len(wall_xy)),
                                        "openings": len(openings), "columns": len(cols), "partitions": len(parts),
                                        "stairs": len(stairs)})
