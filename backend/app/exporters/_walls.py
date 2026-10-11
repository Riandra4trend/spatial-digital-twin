"""Clean wall outlines for exports.

``plan_geometry`` extends every joined wall by half the thicker wall, which is right for walkability but
produces overlapping solids. Exports need clean geometry, so here every wall gets a trapezoidal footprint:

* two walls meeting at a corner are mitred (face lines intersect);
* collinear walls meet flush;
* three or more walls at one point: the straight-through pair meets flush, the others are trimmed to its face;
* a wall ending on the body of another wall (T-junction) is trimmed to that wall's near face.

Footprints are then split into bands along the wall at opening boundaries; each band carries the solid
height intervals left after doors, windows and passages are cut out.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from shapely.geometry import LineString, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.strtree import STRtree

from ..geometry.shapes import JOIN_TOL, WallFrame, opening_interval, wall_frame
from ..schemas.layout import Opening, Wall

COLLINEAR_TOL = math.radians(10.0)    # walls closer than this to straight are treated as collinear
T_MIN_ANGLE = math.radians(15.0)      # a stem must meet the other wall at least this steeply
MAX_MITRE = 3.0                       # longest mitre extension, in multiples of the thicker wall
EPS = 1e-7

Vec = tuple[float, float]


@dataclass(frozen=True)
class WallOutline:
    """Trapezoidal footprint in the wall frame (``s`` along a→b, ``n`` to the left).

    ``a_right``/``a_left`` are the along-wall coordinates where the right (n = -t/2) and left (n = +t/2)
    faces start near ``a``; ``b_right``/``b_left`` where they end near ``b``.
    """

    wall: Wall
    frame: WallFrame
    a_right: float
    a_left: float
    b_right: float
    b_left: float

    @property
    def half(self) -> float:
        return self.wall.thickness / 2.0

    @property
    def s_min(self) -> float:
        return min(self.a_right, self.a_left)

    @property
    def s_max(self) -> float:
        return max(self.b_right, self.b_left)

    def local_polygon(self) -> Polygon:
        h = self.half
        return Polygon([(self.a_right, -h), (self.b_right, -h), (self.b_left, h), (self.a_left, h)])

    def to_plan(self, s: float, n: float) -> Vec:
        return self.frame.at(s, n)

    def polygon(self) -> Polygon:
        return Polygon([self.to_plan(s, n) for s, n in self.local_polygon().exterior.coords[:-1]])


@dataclass(frozen=True)
class WallBand:
    """A slice of a wall between two consecutive opening boundaries."""

    s0: float
    s1: float
    polygon: Polygon                              # wall-local (s, n) coordinates
    solids: tuple[tuple[float, float], ...]       # solid height intervals (relative to the level floor)
    openings: tuple[Opening, ...]                 # openings covering this band

    @property
    def is_gap(self) -> bool:
        return bool(self.openings)


# --------------------------------------------------------------------------------------------------------------
# joint resolution
# --------------------------------------------------------------------------------------------------------------


def _cross(a: Vec, b: Vec) -> float:
    return a[0] * b[1] - a[1] * b[0]


def _dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _intersect(p1: Vec, d1: Vec, p2: Vec, d2: Vec) -> Vec | None:
    den = _cross(d1, d2)
    if abs(den) < 1e-12:
        return None
    t = _cross((p2[0] - p1[0], p2[1] - p1[1]), d2) / den
    return (p1[0] + d1[0] * t, p1[1] + d1[1] * t)


@dataclass
class _End:
    idx: int          # wall index
    end: int          # 0 = a, 1 = b
    point: Vec
    v: Vec            # unit direction from the joint into the wall


class _Resolver:
    def __init__(self, walls: Sequence[Wall]) -> None:
        self.walls = list(walls)
        self.frames = [wall_frame(w) for w in self.walls]
        self.max_half = max((w.thickness for w in self.walls), default=0.0) / 2.0
        # [a_right, a_left, b_right, b_left]
        self.faces = [[0.0, 0.0, f.length, f.length] for f in self.frames]

    # -- face helpers -----------------------------------------------------------------------------------------
    def face_line(self, idx: int, own_side: int) -> tuple[Vec, Vec]:
        f = self.frames[idx]
        h = self.walls[idx].thickness / 2.0
        return (f.ax + f.nx * h * own_side, f.ay + f.ny * h * own_side), (f.ux, f.uy)

    def along(self, idx: int, p: Vec) -> float:
        f = self.frames[idx]
        return (p[0] - f.ax) * f.ux + (p[1] - f.ay) * f.uy

    @staticmethod
    def own_side(e: _End, v_side: int) -> int:
        """Convert a side relative to the joint direction (+1 = left of v) into the wall's own side."""
        return v_side if e.end == 0 else -v_side

    def set_face(self, e: _End, own_side: int, s: float) -> None:
        slot = (0 if own_side < 0 else 1) + (2 if e.end == 1 else 0)
        self.faces[e.idx][slot] = s

    def extend_both(self, e: _End, ext: float) -> None:
        s = -ext if e.end == 0 else self.frames[e.idx].length + ext
        self.set_face(e, -1, s)
        self.set_face(e, 1, s)

    def max_extension(self, e: _End, s: float) -> float:
        """How far a face value reaches beyond the wall end (positive = past the joint)."""
        return -s if e.end == 0 else s - self.frames[e.idx].length

    # -- joints -------------------------------------------------------------------------------------------------
    def two_way(self, e1: _End, e2: _End) -> None:
        sin_a = _cross(e1.v, e2.v)
        if abs(sin_a) < math.sin(COLLINEAR_TOL):
            return  # straight continuation or folded back: flush ends
        limit = MAX_MITRE * max(self.walls[e1.idx].thickness, self.walls[e2.idx].thickness)
        values: list[tuple[_End, int, float]] = []
        # sector e1 -> e2 (counter-clockwise): left face of e1 meets right face of e2, and the reverse sector
        for first, second in ((e1, e2), (e2, e1)):
            p1, d1 = self.face_line(first.idx, self.own_side(first, 1))
            p2, d2 = self.face_line(second.idx, self.own_side(second, -1))
            x = _intersect(p1, d1, p2, d2)
            if x is None:
                return
            values.append((first, self.own_side(first, 1), self.along(first.idx, x)))
            values.append((second, self.own_side(second, -1), self.along(second.idx, x)))
        if any(self.max_extension(e, s) > limit for e, _, s in values):
            ext = max(self.walls[e1.idx].thickness, self.walls[e2.idx].thickness) / 2.0
            self.extend_both(e1, ext)
            self.extend_both(e2, ext)
            return
        for e, side, s in values:
            self.set_face(e, side, s)

    def trim_to_face(self, stem: _End, other: int, other_side: int) -> bool:
        """Trim/extend both faces of ``stem`` to the given face of wall ``other``."""
        p2, d2 = self.face_line(other, other_side)
        new: list[tuple[int, float]] = []
        for own in (-1, 1):
            p1, d1 = self.face_line(stem.idx, own)
            x = _intersect(p1, d1, p2, d2)
            if x is None:
                return False
            new.append((own, self.along(stem.idx, x)))
        limit = MAX_MITRE * max(self.walls[stem.idx].thickness, self.walls[other].thickness)
        if any(self.max_extension(stem, s) > limit for _, s in new):
            return False
        for own, s in new:
            self.set_face(stem, own, s)
        return True

    def multi_way(self, ends: list[_End]) -> None:
        best: tuple[float, int, int] | None = None
        for i in range(len(ends)):
            for j in range(i + 1, len(ends)):
                a, b = ends[i], ends[j]
                if abs(_cross(a.v, b.v)) < math.sin(COLLINEAR_TOL) and _dot(a.v, b.v) < 0:
                    score = min(self.walls[a.idx].thickness, self.walls[b.idx].thickness)
                    if best is None or score > best[0]:
                        best = (score, i, j)
        if best is None:
            ext = max(self.walls[e.idx].thickness for e in ends) / 2.0
            for e in ends:
                self.extend_both(e, ext)
            return
        through = ends[best[1]]
        f = self.frames[through.idx]
        for k, e in enumerate(ends):
            if k in (best[1], best[2]):
                continue
            side = 1 if _cross((f.ux, f.uy), e.v) > 0 else -1
            if not self.trim_to_face(e, through.idx, side):
                self.extend_both(e, 0.0)

    def t_junction(self, e: _End, tree: STRtree, lines: list[LineString]) -> None:
        w = self.walls[e.idx]
        reach = self.max_half + JOIN_TOL
        best: tuple[float, int] | None = None
        for k in tree.query(Point(e.point), predicate="dwithin", distance=reach):
            k = int(k)
            if k == e.idx or self.walls[k].level != w.level:
                continue
            other = self.walls[k]
            fo = self.frames[k]
            if abs(_cross(e.v, (fo.ux, fo.uy))) < math.sin(T_MIN_ANGLE):
                continue
            s = self.along(k, e.point)
            if s < -JOIN_TOL or s > fo.length + JOIN_TOL:
                continue
            d = lines[k].distance(Point(e.point))
            if d > other.thickness / 2.0 + JOIN_TOL:
                continue
            if best is None or d < best[0]:
                best = (d, k)
        if best is None:
            return
        k = best[1]
        fo = self.frames[k]
        side = 1 if _dot(e.v, (fo.nx, fo.ny)) > 0 else -1
        self.trim_to_face(e, k, side)

    def run(self, tol: float) -> list[WallOutline]:
        ends: list[_End] = []
        for i, f in enumerate(self.frames):
            ends.append(_End(i, 0, (f.ax, f.ay), (f.ux, f.uy)))
            ends.append(_End(i, 1, (f.ax + f.ux * f.length, f.ay + f.uy * f.length), (-f.ux, -f.uy)))
        # cluster wall ends closer than ``tol`` (union-find over a spatial index)
        parent = list(range(len(ends)))

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        if ends:
            pts = [Point(e.point) for e in ends]
            tree = STRtree(pts)
            left, right = tree.query(pts, predicate="dwithin", distance=tol)
            for i, j in zip(left.tolist(), right.tolist()):
                if i < j and ends[i].idx != ends[j].idx and \
                        self.walls[ends[i].idx].level == self.walls[ends[j].idx].level:
                    ri, rj = find(i), find(j)
                    if ri != rj:
                        parent[ri] = rj
        clusters: dict[int, list[_End]] = {}
        for i, e in enumerate(ends):
            clusters.setdefault(find(i), []).append(e)

        lines = [LineString([w.a, w.b]) for w in self.walls]
        line_tree = STRtree(lines) if lines else None
        for members in clusters.values():
            if len(members) == 1:
                if line_tree is not None:
                    self.t_junction(members[0], line_tree, lines)
            elif len(members) == 2:
                self.two_way(members[0], members[1])
            else:
                self.multi_way(members)

        out: list[WallOutline] = []
        for i, w in enumerate(self.walls):
            ar, al, br, bl = self.faces[i]
            if not (ar < br - 1e-6 and al < bl - 1e-6):
                L = self.frames[i].length
                ar, al, br, bl = 0.0, 0.0, L, L
            out.append(WallOutline(w, self.frames[i], ar, al, br, bl))
        return out


def resolve_outlines(walls: Sequence[Wall], tol: float = JOIN_TOL) -> dict[str, WallOutline]:
    """Clean, non-overlapping footprints for every wall (per level; walls on different levels never join)."""
    return {o.wall.id: o for o in _Resolver(walls).run(tol)}


# --------------------------------------------------------------------------------------------------------------
# bands
# --------------------------------------------------------------------------------------------------------------


def subtract_intervals(base: Sequence[tuple[float, float]], cuts: Sequence[tuple[float, float]],
                       min_len: float = 1e-4) -> list[tuple[float, float]]:
    out = [(a, b) for a, b in base if b - a > min_len]
    for c0, c1 in cuts:
        nxt: list[tuple[float, float]] = []
        for a, b in out:
            if c1 <= a or c0 >= b:
                nxt.append((a, b))
                continue
            if c0 - a > min_len:
                nxt.append((a, c0))
            if b - c1 > min_len:
                nxt.append((c1, b))
        out = nxt
    return out


def opening_void(op: Opening, height: float) -> tuple[float, float]:
    """Height interval removed from the wall by an opening (doors and passages start at the floor)."""
    bottom = max(0.0, op.sill)
    top = bottom + op.height
    return (max(0.0, bottom), min(height, top))


def _largest_polygon(g: BaseGeometry) -> Polygon | None:
    if g.is_empty:
        return None
    if isinstance(g, Polygon):
        return g
    polys = [p for p in getattr(g, "geoms", []) if isinstance(p, Polygon) and not p.is_empty]
    return max(polys, key=lambda p: p.area) if polys else None


def wall_bands(outline: WallOutline, openings: Sequence[Opening], min_band: float = 1e-4) -> list[WallBand]:
    """Split a wall footprint at opening boundaries; every band knows its solid height intervals."""
    w = outline.wall
    height = w.height
    spans = [(opening_interval(op, w), op) for op in openings]
    cuts = {outline.s_min, outline.s_max}
    for (s0, s1), _ in spans:
        cuts.add(min(max(s0, outline.s_min), outline.s_max))
        cuts.add(min(max(s1, outline.s_min), outline.s_max))
    breaks = sorted(cuts)
    merged: list[float] = []
    for b in breaks:
        if not merged or b - merged[-1] > min_band:
            merged.append(b)
        else:
            merged[-1] = max(merged[-1], b)
    poly = outline.local_polygon()
    h2 = outline.half * 2.0 + 1.0
    bands: list[WallBand] = []
    for b0, b1 in zip(merged, merged[1:]):
        mid = (b0 + b1) / 2.0
        cover = tuple(op for (s0, s1), op in spans if s0 - EPS <= mid <= s1 + EPS and s1 - s0 > min_band)
        voids = sorted(opening_void(op, height) for op in cover)
        solids = tuple(subtract_intervals([(0.0, height)], voids))
        piece = _largest_polygon(poly.intersection(box(b0, -h2, b1, h2)))
        if piece is None or piece.area < 1e-9:
            continue
        bands.append(WallBand(b0, b1, piece, solids, cover))
    return bands


def local_to_plan(outline: WallOutline, poly: Polygon) -> Polygon:
    ext = [outline.to_plan(s, n) for s, n in poly.exterior.coords[:-1]]
    holes = [[outline.to_plan(s, n) for s, n in r.coords[:-1]] for r in poly.interiors]
    return Polygon(ext, holes)


def solid_pieces(outline: WallOutline, bands: Sequence[WallBand]) -> list[Polygon]:
    """Plan-view wall pieces: consecutive bands without openings, merged (gaps left at every opening)."""
    pieces: list[Polygon] = []
    run: list[WallBand] = []

    def flush() -> None:
        if not run:
            return
        if len(run) == 1:
            local = run[0].polygon
        else:
            from shapely.ops import unary_union

            local = _largest_polygon(unary_union([b.polygon for b in run]))
        run.clear()
        if local is not None and local.area > 1e-9:
            pieces.append(local_to_plan(outline, local.simplify(0.0)))

    for b in bands:
        if b.is_gap:
            flush()
        else:
            run.append(b)
    flush()
    return pieces


# --------------------------------------------------------------------------------------------------------------
# sides
# --------------------------------------------------------------------------------------------------------------


def side_inside(frame: WallFrame, s: float, offset: float, region: BaseGeometry) -> tuple[bool, bool]:
    """Whether points at ``offset`` to the left / right of the wall at ``s`` lie inside ``region``."""
    if region is None or region.is_empty:
        return False, False
    left = region.covers(Point(frame.at(s, offset)))
    right = region.covers(Point(frame.at(s, -offset)))
    return left, right


def swing_side(frame: WallFrame, s_mid: float, half: float, floor: BaseGeometry, swing: str) -> int:
    """+1 if a door leaf opens to the wall's left (+n), -1 for the right side.

    ``in`` opens towards the interior (the side covered by the floor), ``out`` towards the other side;
    for interior walls (floor on both sides) ``in`` means the left side.
    """
    left, right = side_inside(frame, s_mid, half + 0.3, floor)
    inside = 1 if (left or not right) else -1
    return -inside if swing == "out" else inside


def exterior_side(outline: WallOutline, building: BaseGeometry) -> int:
    """+1 / -1 if the wall's left / right side faces outside the building footprint, 0 for interior walls."""
    if building is None or building.is_empty:
        return 0
    f = outline.frame
    off = outline.half + 0.25
    votes = 0
    for t in (0.2, 0.5, 0.8):
        left, right = side_inside(f, f.length * t, off, building)
        if left and not right:
            votes -= 1
        elif right and not left:
            votes += 1
    if votes > 0:
        return 1
    if votes < 0:
        return -1
    return 0
