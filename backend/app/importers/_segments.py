"""2D line-work utilities shared by the DXF and raster importers.

Units are whatever the caller works in (metres for DXF, pixels for images); every tolerance is a parameter.

* :func:`merge_collinear` - join collinear, overlapping or touching segments into maximal segments;
* :func:`pair_parallel` - turn pairs of parallel face lines (double-line walls) into centre lines with a
  thickness; returns the unpaired remainders as well;
* :func:`join_corners` / :func:`snap_tees` - extend or trim centre lines so walls meet at L-corners and
  T-junctions (walls drawn as faces end at the other wall's face, centre lines must meet at its centre line);
* :func:`merge_wall_lines` - merge collinear touching centre lines of the same thickness and kind;
* :func:`collinear_gaps` - gaps between consecutive collinear centre lines (door / window / passage candidates).
"""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

import numpy as np
from shapely.geometry import LineString, Point
from shapely.strtree import STRtree

Interval = tuple[float, float]


@dataclass(slots=True)
class Seg:
    """A plain line segment with a free-form tag (layer role, wall kind ...)."""

    x1: float
    y1: float
    x2: float
    y2: float
    tag: str = ""
    weight: float = 1.0

    @property
    def length(self) -> float:
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)

    @property
    def p1(self) -> np.ndarray:
        return np.array([self.x1, self.y1])

    @property
    def p2(self) -> np.ndarray:
        return np.array([self.x2, self.y2])

    def unit(self) -> np.ndarray:
        d = self.p2 - self.p1
        n = float(np.hypot(*d))
        return d / n if n > 0 else np.array([1.0, 0.0])

    def line(self) -> LineString:
        return LineString([(self.x1, self.y1), (self.x2, self.y2)])


@dataclass(slots=True)
class WallLine:
    """Centre line of a wall candidate."""

    a: np.ndarray
    b: np.ndarray
    t: float
    kind: str = "wall"
    conf: float = 1.0
    single: bool = False          # drawn as a single line (thickness guessed)
    meta: dict = field(default_factory=dict)

    @property
    def length(self) -> float:
        return float(np.hypot(*(self.b - self.a)))

    def unit(self) -> np.ndarray:
        d = self.b - self.a
        n = float(np.hypot(*d))
        return d / n if n > 0 else np.array([1.0, 0.0])

    def normal(self) -> np.ndarray:
        u = self.unit()
        return np.array([-u[1], u[0]])

    def line(self) -> LineString:
        return LineString([tuple(self.a), tuple(self.b)])

    def endpoint(self, end: int) -> np.ndarray:
        return self.a if end == 0 else self.b

    def set_endpoint(self, end: int, p: np.ndarray) -> None:
        if end == 0:
            self.a = np.asarray(p, dtype=float)
        else:
            self.b = np.asarray(p, dtype=float)


# --------------------------------------------------------------------------------------------------------------
# interval helpers
# --------------------------------------------------------------------------------------------------------------


def merge_intervals(items: Iterable[Interval], gap: float = 0.0) -> list[Interval]:
    out: list[list[float]] = []
    for a, b in sorted((min(a, b), max(a, b)) for a, b in items):
        if out and a <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def subtract(base: Sequence[Interval], cuts: Iterable[Interval]) -> list[Interval]:
    out = list(base)
    for c0, c1 in cuts:
        nxt: list[Interval] = []
        for a, b in out:
            if c1 <= a or c0 >= b:
                nxt.append((a, b))
                continue
            if c0 > a:
                nxt.append((a, c0))
            if c1 < b:
                nxt.append((c1, b))
        out = nxt
    return out


def intersect(xs: Sequence[Interval], ys: Sequence[Interval]) -> list[Interval]:
    out: list[Interval] = []
    for a0, a1 in xs:
        for b0, b1 in ys:
            lo, hi = max(a0, b0), min(a1, b1)
            if hi > lo:
                out.append((lo, hi))
    return out


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[ra] = rb

    def groups(self) -> dict[int, list[int]]:
        out: dict[int, list[int]] = {}
        for i in range(len(self.parent)):
            out.setdefault(self.find(i), []).append(i)
        return out


def _near_pairs(lines: Sequence[LineString], distance: float) -> list[tuple[int, int]]:
    if len(lines) < 2:
        return []
    tree = STRtree(list(lines))
    left, right = tree.query(list(lines), predicate="dwithin", distance=distance)
    return [(int(i), int(j)) for i, j in zip(left.tolist(), right.tolist()) if i < j]


# --------------------------------------------------------------------------------------------------------------
# collinear merge (raw segments)
# --------------------------------------------------------------------------------------------------------------


def merge_collinear(segs: Sequence[Seg], *, angle_tol: float, dist_tol: float, gap_tol: float,
                    by_tag: bool = True) -> list[Seg]:
    """Merge collinear segments (same tag) that overlap or touch (gap ≤ ``gap_tol``)."""
    segs = [s for s in segs if s.length > 1e-9]
    if len(segs) < 2:
        return list(segs)
    lines = [s.line() for s in segs]
    uf = _UnionFind(len(segs))
    sin_tol = math.sin(angle_tol)
    units = [s.unit() for s in segs]
    for i, j in _near_pairs(lines, gap_tol + dist_tol):
        if by_tag and segs[i].tag != segs[j].tag:
            continue
        ui, uj = units[i], units[j]
        if abs(ui[0] * uj[1] - ui[1] * uj[0]) > sin_tol:
            continue
        ni = np.array([-ui[1], ui[0]])
        if abs((segs[j].p1 - segs[i].p1) @ ni) > dist_tol or abs((segs[j].p2 - segs[i].p1) @ ni) > dist_tol:
            continue
        uf.union(i, j)
    out: list[Seg] = []
    for members in uf.groups().values():
        if len(members) == 1:
            out.append(segs[members[0]])
            continue
        longest = max(members, key=lambda k: segs[k].length)
        ref = units[longest]
        dirs = np.array([units[k] if units[k] @ ref >= 0 else -units[k] for k in members])
        w = np.array([segs[k].length * segs[k].weight for k in members])
        u = (dirs * w[:, None]).sum(0)
        u /= np.linalg.norm(u)
        n = np.array([-u[1], u[0]])
        mids = np.array([(segs[k].p1 + segs[k].p2) / 2 for k in members])
        c = (mids * w[:, None]).sum(0) / w.sum()
        off = float(c @ n)
        spans = []
        for k in members:
            t1, t2 = float(segs[k].p1 @ u), float(segs[k].p2 @ u)
            spans.append((min(t1, t2), max(t1, t2)))
        for a, b in merge_intervals(spans, gap_tol):
            p, q = u * a + n * off, u * b + n * off
            out.append(Seg(float(p[0]), float(p[1]), float(q[0]), float(q[1]), segs[longest].tag,
                           max(segs[k].weight for k in members)))
    return out


# --------------------------------------------------------------------------------------------------------------
# parallel pairing (double-line walls)
# --------------------------------------------------------------------------------------------------------------

AcceptFn = Callable[[np.ndarray, np.ndarray, float], bool]


def pair_parallel(segs: Sequence[Seg], *, min_d: float, max_d: float, angle_tol: float, min_overlap: float,
                  min_leftover: float = 0.0, accept: AcceptFn | None = None,
                  compatible: Callable[[Seg, Seg], bool] | None = None) -> tuple[list[WallLine], list[Seg]]:
    """Pair parallel face lines ``min_d``–``max_d`` apart into centre lines (thickness = spacing).

    Closest pairs are taken first; a face can pair along several sub-intervals (a long outer wall face with
    several inner faces), but every stretch of a face is used once. ``accept(a, b, t)`` can veto a centre line.
    Returns ``(centre lines, unpaired remainders)``.
    """
    segs = [s for s in segs if s.length > 1e-9]
    n = len(segs)
    if n == 0:
        return [], []
    units = [s.unit() for s in segs]
    lengths = [s.length for s in segs]
    sin_tol = math.sin(angle_tol)
    cands: list[tuple[float, float, int, int]] = []
    for i, j in _near_pairs([s.line() for s in segs], max_d * 1.05):
        if compatible is not None and not compatible(segs[i], segs[j]):
            continue
        ui, uj = units[i], units[j]
        if abs(ui[0] * uj[1] - ui[1] * uj[0]) > sin_tol:
            continue
        p1 = segs[i].p1
        ni = np.array([-ui[1], ui[0]])
        tj = sorted([float((segs[j].p1 - p1) @ ui), float((segs[j].p2 - p1) @ ui)])
        lo, hi = max(0.0, tj[0]), min(lengths[i], tj[1])
        if hi - lo < min_overlap:
            continue
        mid = p1 + ui * ((lo + hi) / 2)
        dj = abs(float((_closest_on_line(segs[j], mid) - mid) @ ni))
        if dj < min_d or dj > max_d:
            continue
        cands.append((dj, -(hi - lo), i, j))
    cands.sort()
    claimed: list[list[Interval]] = [[] for _ in range(n)]
    walls: list[WallLine] = []
    for _, _, i, j in cands:
        si, sj = segs[i], segs[j]
        ui = units[i]
        p1 = si.p1
        tj = sorted([float((sj.p1 - p1) @ ui), float((sj.p2 - p1) @ ui)])
        lo, hi = max(0.0, tj[0]), min(lengths[i], tj[1])
        free_i = subtract([(lo, hi)], merge_intervals(claimed[i]))
        # j's claimed stretches, mapped into i's parameter
        uj = units[j]
        mapped = []
        for a, b in claimed[j]:
            pa, pb = sj.p1 + uj * a, sj.p1 + uj * b
            ta, tb = float((pa - p1) @ ui), float((pb - p1) @ ui)
            mapped.append((min(ta, tb), max(ta, tb)))
        free = subtract(free_i, merge_intervals(mapped))
        for a, b in free:
            if b - a < min_overlap:
                continue
            pa_i, pb_i = p1 + ui * a, p1 + ui * b
            qa, qb = _closest_on_line(sj, pa_i), _closest_on_line(sj, pb_i)
            ca, cb = (pa_i + qa) / 2, (pb_i + qb) / 2
            t = float((np.linalg.norm(pa_i - qa) + np.linalg.norm(pb_i - qb)) / 2)
            if accept is not None and not accept(ca, cb, t):
                continue
            walls.append(WallLine(ca, cb, t, meta={"faces": (i, j)}))
            claimed[i].append((a, b))
            sa, sb = float((qa - sj.p1) @ uj), float((qb - sj.p1) @ uj)
            claimed[j].append((min(sa, sb), max(sa, sb)))
    leftovers: list[Seg] = []
    for k, s in enumerate(segs):
        u = units[k]
        for a, b in subtract([(0.0, lengths[k])], merge_intervals(claimed[k])):
            if b - a <= min_leftover:
                continue
            p, q = s.p1 + u * a, s.p1 + u * b
            leftovers.append(Seg(float(p[0]), float(p[1]), float(q[0]), float(q[1]), s.tag, s.weight))
    return walls, leftovers


def _closest_on_line(s: Seg, p: np.ndarray) -> np.ndarray:
    u = s.unit()
    return s.p1 + u * float((p - s.p1) @ u)


# --------------------------------------------------------------------------------------------------------------
# joints
# --------------------------------------------------------------------------------------------------------------


def _line_intersection(p: np.ndarray, u: np.ndarray, q: np.ndarray, v: np.ndarray) -> np.ndarray | None:
    den = u[0] * v[1] - u[1] * v[0]
    if abs(den) < 1e-12:
        return None
    w = q - p
    t = (w[0] * v[1] - w[1] * v[0]) / den
    return p + u * t


def join_corners(lines: list[WallLine], *, reach: Callable[[WallLine, WallLine], float], min_angle: float,
                 tol: float) -> set[tuple[int, int]]:
    """Move pairs of nearby endpoints of non-parallel lines to the intersection of the two lines.

    ``reach(a, b)`` is how far an endpoint of ``a`` may move to meet ``b`` (e.g. half of b's thickness plus a
    tolerance). Each endpoint joins at most once; the closest corners go first. Returns joined (line, end) keys.
    """
    if len(lines) < 2:
        return set()
    sin_min = math.sin(min_angle)
    max_reach = max(reach(l, l) for l in lines)
    pts = [Point(*lines[k // 2].endpoint(k % 2)) for k in range(2 * len(lines))]
    tree = STRtree(pts)
    left, right = tree.query(pts, predicate="dwithin", distance=2.5 * max_reach + tol)
    cands: list[tuple[float, int, int, int, int, np.ndarray]] = []
    for i, j in zip(left.tolist(), right.tolist()):
        li, ei, lj, ej = i // 2, i % 2, j // 2, j % 2
        if li >= lj:
            continue
        A, B = lines[li], lines[lj]
        ua, ub = A.unit(), B.unit()
        if abs(ua[0] * ub[1] - ua[1] * ub[0]) < sin_min:
            continue
        x = _line_intersection(A.a, ua, B.a, ub)
        if x is None:
            continue
        pa, pb = A.endpoint(ei), B.endpoint(ej)
        da, db = float(np.linalg.norm(x - pa)), float(np.linalg.norm(x - pb))
        if da > reach(A, B) + tol or db > reach(B, A) + tol:
            continue
        # the joint must lie at the ends (never fold a line back over most of its length)
        if not _keeps_direction(A, ei, x) or not _keeps_direction(B, ej, x):
            continue
        cands.append((da + db, li, ei, lj, ej, x))
    cands.sort(key=lambda c: c[0])
    used: set[tuple[int, int]] = set()
    for _, li, ei, lj, ej, x in cands:
        if (li, ei) in used or (lj, ej) in used:
            continue
        lines[li].set_endpoint(ei, x)
        lines[lj].set_endpoint(ej, x)
        used.add((li, ei))
        used.add((lj, ej))
    return used


def _keeps_direction(line: WallLine, end: int, new_point: np.ndarray) -> bool:
    other = line.endpoint(1 - end)
    old = line.endpoint(end)
    d_old = old - other
    d_new = new_point - other
    return float(d_old @ d_new) > 0 and float(np.linalg.norm(d_new)) > 1e-6


def snap_tees(lines: list[WallLine], *, reach: Callable[[WallLine, WallLine], float], min_angle: float,
              tol: float, skip: set[tuple[int, int]] | None = None) -> set[tuple[int, int]]:
    """Extend / trim free endpoints that end on (or inside) another wall to that wall's centre line.

    Returns the (line index, end) keys that were moved.
    """
    if len(lines) < 2:
        return set()
    skip = skip or set()
    sin_min = math.sin(min_angle)
    geoms = [l.line() for l in lines]
    tree = STRtree(geoms)
    max_t = max(l.t for l in lines)
    moved: set[tuple[int, int]] = set()
    for li, A in enumerate(lines):
        for end in (0, 1):
            if (li, end) in skip:
                continue
            p = A.endpoint(end)
            best: tuple[float, np.ndarray] | None = None
            for k in tree.query(Point(*p), predicate="dwithin", distance=max_t + tol):
                k = int(k)
                if k == li:
                    continue
                B = lines[k]
                ua, ub = A.unit(), B.unit()
                if abs(ua[0] * ub[1] - ua[1] * ub[0]) < sin_min:
                    continue
                x = _line_intersection(A.a, ua, B.a, ub)
                if x is None:
                    continue
                s = float((x - B.a) @ ub)
                if s < -tol or s > B.length + tol:
                    continue
                d = float(np.linalg.norm(x - p))
                if d > reach(A, B) + tol or not _keeps_direction(A, end, x):
                    continue
                if best is None or d < best[0]:
                    best = (d, x)
            if best is not None:
                if best[0] > 1e-9:
                    A.set_endpoint(end, best[1])
                    geoms[li] = A.line()
                moved.add((li, end))
    return moved


# --------------------------------------------------------------------------------------------------------------
# merging and gaps of centre lines
# --------------------------------------------------------------------------------------------------------------


def _collinear(A: WallLine, B: WallLine, sin_tol: float, dist_tol: float) -> bool:
    ua, ub = A.unit(), B.unit()
    if abs(ua[0] * ub[1] - ua[1] * ub[0]) > sin_tol:
        return False
    n = A.normal()
    return abs(float((B.a - A.a) @ n)) <= dist_tol and abs(float((B.b - A.a) @ n)) <= dist_tol


def merge_wall_lines(lines: Sequence[WallLine], *, angle_tol: float, dist_tol: float, gap_tol: float,
                     thick_tol: float) -> list[WallLine]:
    """Merge collinear centre lines (same kind, similar thickness) that overlap or touch."""
    lines = [l for l in lines if l.length > 1e-9]
    if len(lines) < 2:
        return list(lines)
    sin_tol = math.sin(angle_tol)
    uf = _UnionFind(len(lines))
    geoms = [l.line() for l in lines]
    for i, j in _near_pairs(geoms, gap_tol + dist_tol):
        A, B = lines[i], lines[j]
        if A.kind != B.kind or abs(A.t - B.t) > thick_tol or A.single != B.single:
            continue
        if _collinear(A, B, sin_tol, dist_tol) and geoms[i].distance(geoms[j]) <= gap_tol:
            uf.union(i, j)
    out: list[WallLine] = []
    for members in uf.groups().values():
        if len(members) == 1:
            out.append(lines[members[0]])
            continue
        out.extend(_merge_group([lines[k] for k in members], gap_tol))
    return out


def _merge_group(group: Sequence[WallLine], gap_tol: float) -> list[WallLine]:
    ref = max(group, key=lambda l: l.length)
    u = ref.unit()
    n = ref.normal()
    w = np.array([l.length for l in group])
    off = float(sum(float(((l.a + l.b) / 2) @ n) * wl for l, wl in zip(group, w)) / w.sum())
    spans = [(min(float(l.a @ u), float(l.b @ u)), max(float(l.a @ u), float(l.b @ u))) for l in group]
    t = float(sum(l.t * wl for l, wl in zip(group, w)) / w.sum())
    conf = float(sum(l.conf * wl for l, wl in zip(group, w)) / w.sum())
    out = []
    for a, b in merge_intervals(spans, gap_tol):
        out.append(WallLine(u * a + n * off, u * b + n * off, t, ref.kind, conf, ref.single, dict(ref.meta)))
    return out


@dataclass
class Gap:
    """Opening between two collinear centre lines: line ``i`` ends at ``p``, line ``j`` starts at ``q``."""

    i: int
    j: int
    p: np.ndarray
    q: np.ndarray

    @property
    def width(self) -> float:
        return float(np.linalg.norm(self.q - self.p))

    @property
    def center(self) -> np.ndarray:
        return (self.p + self.q) / 2


def collinear_gaps(lines: Sequence[WallLine], *, min_gap: float, max_gap: float, angle_tol: float,
                   dist_tol: float, thick_tol: float) -> list[Gap]:
    """Gaps between consecutive collinear centre lines of the same kind and similar thickness."""
    if len(lines) < 2:
        return []
    sin_tol = math.sin(angle_tol)
    geoms = [l.line() for l in lines]
    uf = _UnionFind(len(lines))
    for i, j in _near_pairs(geoms, max_gap + dist_tol):
        A, B = lines[i], lines[j]
        if A.kind != B.kind or abs(A.t - B.t) > thick_tol:
            continue
        if _collinear(A, B, sin_tol, dist_tol):
            uf.union(i, j)
    gaps: list[Gap] = []
    for members in uf.groups().values():
        if len(members) < 2:
            continue
        ref = max((lines[k] for k in members), key=lambda l: l.length)
        u = ref.unit()
        spans = []
        for k in members:
            ta, tb = float(lines[k].a @ u), float(lines[k].b @ u)
            spans.append((min(ta, tb), max(ta, tb), k))
        spans.sort()
        reach_end, reach_idx = spans[0][1], spans[0][2]
        for lo, hi, k in spans[1:]:
            g = lo - reach_end
            if min_gap <= g <= max_gap:
                A, B = lines[reach_idx], lines[k]
                p = A.a if abs(float(A.a @ u) - reach_end) < abs(float(A.b @ u) - reach_end) else A.b
                q = B.a if abs(float(B.a @ u) - lo) < abs(float(B.b @ u) - lo) else B.b
                gaps.append(Gap(reach_idx, k, p.copy(), q.copy()))
            if hi > reach_end:
                reach_end, reach_idx = hi, k
    return gaps


def dominant_angle(lines: Iterable[tuple[np.ndarray, np.ndarray]], bins: int = 360,
                   window: float = math.radians(5.0)) -> float:
    """Length-weighted dominant orientation modulo 90°, in radians within [-π/4, π/4).

    Orientations are 4-fold symmetric, so each segment angle θ is mapped to φ = 4θ on the circle; the mode of a
    smoothed φ histogram is refined with the weighted circular mean of the segments within ``window`` of it
    (exact for rectilinear plans, not biased by diagonal walls).
    """
    phis: list[float] = []
    weights: list[float] = []
    for a, b in lines:
        d = np.asarray(b, float) - np.asarray(a, float)
        length = float(np.hypot(*d))
        if length <= 0:
            continue
        phis.append((4.0 * math.atan2(d[1], d[0])) % (2 * math.pi))
        weights.append(length)
    if not phis:
        return 0.0
    phi = np.array(phis)
    w = np.array(weights)
    hist, _ = np.histogram(phi, bins=bins, range=(0.0, 2 * math.pi), weights=w)
    kernel = np.array([0.25, 0.5, 1.0, 0.5, 0.25])
    smooth = np.convolve(np.concatenate([hist[-2:], hist, hist[:2]]), kernel, mode="valid")
    phi0 = (int(np.argmax(smooth)) + 0.5) / bins * 2 * math.pi
    diff = (phi - phi0 + math.pi) % (2 * math.pi) - math.pi
    sel = np.abs(diff) <= 4.0 * window
    if not np.any(sel):
        sel = np.ones_like(phi, dtype=bool)
    mean = math.atan2(float((w[sel] * np.sin(phi[sel])).sum()), float((w[sel] * np.cos(phi[sel])).sum()))
    theta = mean / 4.0
    return (theta + math.pi / 4) % (math.pi / 2) - math.pi / 4
