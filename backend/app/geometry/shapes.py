"""2D plan geometry derived from a layout (Shapely)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import shapely
from shapely import affinity
from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from ..library.catalog import category_props, get_item
from ..schemas.layout import Column, Layout, LayoutObject, Opening, Wall

EMPTY = Polygon()
JOIN_TOL = 0.03          # wall endpoints closer than this are considered joined
OPENING_EPS = 0.06       # door rectangles stick out of the wall faces so rooms on both sides connect
HEADROOM = 2.0           # objects mounted above this height do not block walking


def as_polygonal(g: BaseGeometry | None) -> Polygon | MultiPolygon:
    """Keep only the polygonal part of a geometry (make_valid can return collections)."""
    if g is None or g.is_empty:
        return EMPTY
    if not g.is_valid:
        g = shapely.make_valid(g)
    if isinstance(g, (Polygon, MultiPolygon)):
        return g
    if isinstance(g, GeometryCollection):
        polys = [p for p in g.geoms if isinstance(p, (Polygon, MultiPolygon)) and not p.is_empty]
        return unary_union(polys) if polys else EMPTY
    return EMPTY


def polygon_from_coords(coords) -> Polygon | MultiPolygon:
    if len(coords) < 3:
        return EMPTY
    return as_polygonal(Polygon(coords))


def object_footprint(o: LayoutObject, pad: float = 0.0) -> Polygon:
    w, d, _ = o.size
    hw, hd = max(w / 2 + pad, 0.005), max(d / 2 + pad, 0.005)
    if o.shape == "round":
        poly = affinity.scale(Point(0, 0).buffer(1.0, quad_segs=12), hw, hd)
    else:
        poly = box(-hw, -hd, hw, hd)
    if o.rotation:
        poly = affinity.rotate(poly, o.rotation, origin=(0, 0), use_radians=True)
    return affinity.translate(poly, o.position[0], o.position[1])


def object_z_range(o: LayoutObject) -> tuple[float, float]:
    return o.elevation, o.elevation + o.size[2]


def z_overlap(a: LayoutObject, b: LayoutObject) -> bool:
    a0, a1 = object_z_range(a)
    b0, b1 = object_z_range(b)
    return a0 < b1 - 1e-3 and b0 < a1 - 1e-3


def blocks_walking(o: LayoutObject) -> bool:
    props = category_props(o.category)
    if props.overlay or not props.blocks_walking:
        return False
    if o.elevation >= HEADROOM:
        return False
    return o.size[2] > 0.05


def column_polygon(c: Column) -> Polygon:
    w, d = c.size
    if c.shape == "round":
        poly = affinity.scale(Point(0, 0).buffer(1.0, quad_segs=12), w / 2, d / 2)
    else:
        poly = box(-w / 2, -d / 2, w / 2, d / 2)
    if c.rotation:
        poly = affinity.rotate(poly, c.rotation, origin=(0, 0), use_radians=True)
    return affinity.translate(poly, c.center[0], c.center[1])


@dataclass(frozen=True)
class WallFrame:
    ax: float
    ay: float
    ux: float
    uy: float
    nx: float
    ny: float
    length: float

    def at(self, s: float, n: float = 0.0) -> tuple[float, float]:
        return (self.ax + self.ux * s + self.nx * n, self.ay + self.uy * s + self.ny * n)


def wall_frame(w: Wall) -> WallFrame:
    (ax, ay), (bx, by) = w.a, w.b
    length = math.hypot(bx - ax, by - ay)
    ux, uy = (bx - ax) / length, (by - ay) / length
    return WallFrame(ax, ay, ux, uy, -uy, ux, length)


def _joined_ends(walls: list[Wall]) -> dict[str, tuple[float, float]]:
    """Per wall, how far to extend each end so corners close (half the thickest joined wall)."""
    ends = {w.id: [0.0, 0.0] for w in walls}
    pts = [(w, i, (w.a if i == 0 else w.b)) for w in walls for i in (0, 1)]
    for i, (w1, e1, p1) in enumerate(pts):
        for w2, e2, p2 in pts[i + 1:]:
            if w1.id == w2.id:
                continue
            if math.dist(p1, p2) <= JOIN_TOL:
                ext = max(w1.thickness, w2.thickness) / 2
                ends[w1.id][e1] = max(ends[w1.id][e1], ext)
                ends[w2.id][e2] = max(ends[w2.id][e2], ext)
    return {k: (v[0], v[1]) for k, v in ends.items()}


def wall_polygon(w: Wall, ext_a: float = 0.0, ext_b: float = 0.0) -> Polygon:
    f = wall_frame(w)
    t = w.thickness / 2
    return Polygon([f.at(-ext_a, -t), f.at(f.length + ext_b, -t), f.at(f.length + ext_b, t), f.at(-ext_a, t)])


def opening_interval(op: Opening, w: Wall) -> tuple[float, float]:
    """Along-wall [start, end] of an opening, clamped to the wall."""
    L = w.length
    half = min(op.width, L) / 2
    c = min(max(op.offset, half), L - half)
    return c - half, c + half


def opening_polygon(op: Opening, w: Wall, eps: float = OPENING_EPS) -> Polygon:
    f = wall_frame(w)
    s0, s1 = opening_interval(op, w)
    t = w.thickness / 2 + eps
    return Polygon([f.at(s0, -t), f.at(s1, -t), f.at(s1, t), f.at(s0, t)])


def opening_center(op: Opening, w: Wall) -> tuple[float, float]:
    s0, s1 = opening_interval(op, w)
    return wall_frame(w).at((s0 + s1) / 2)


def opening_clearance_polygons(op: Opening, w: Wall, depth: float) -> list[Polygon]:
    """Rectangles in front of and behind an opening that must stay free (DT-FR-34)."""
    if depth <= 0:
        return []
    f = wall_frame(w)
    s0, s1 = opening_interval(op, w)
    t = w.thickness / 2
    out = []
    for sign in (-1, 1):
        n0, n1 = sign * t, sign * (t + depth)
        out.append(Polygon([f.at(s0, n0), f.at(s1, n0), f.at(s1, n1), f.at(s0, n1)]))
    return out


def opening_landing(op: Opening, w: Wall, depth: float = 1.2, margin: float = 0.3) -> Polygon:
    """Free area in front of and behind a doorway (width + margin each side, ``depth`` each side)."""
    f = wall_frame(w)
    s0, s1 = opening_interval(op, w)
    t = w.thickness / 2 + depth
    return Polygon([f.at(s0 - margin, -t), f.at(s1 + margin, -t), f.at(s1 + margin, t), f.at(s0 - margin, t)])


def opening_approach_points(op: Opening, w: Wall, dist: float = 0.6) -> list[tuple[float, float]]:
    f = wall_frame(w)
    s0, s1 = opening_interval(op, w)
    s = (s0 + s1) / 2
    t = w.thickness / 2
    return [f.at(s, -(t + dist)), f.at(s, t + dist)]


@dataclass
class PlanGeometry:
    """Cached derived geometry for one level of a layout."""

    layout: Layout
    floor: Polygon | MultiPolygon
    floor_known: bool
    walls: dict[str, Polygon]
    walls_solid: Polygon | MultiPolygon           # walls with door/opening gaps cut out
    door_gaps: Polygon | MultiPolygon             # walkable passages through walls
    footprints: dict[str, Polygon]
    obstacles: Polygon | MultiPolygon             # blocking objects + columns + no-go zones + stairs
    walkable: Polygon | MultiPolygon
    columns: dict[str, Polygon] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def floor_area(self) -> float:
        return float(self.floor.area)


def derive_floor(layout: Layout, wall_polys: dict[str, Polygon]) -> tuple[Polygon | MultiPolygon, bool, list[str]]:
    warnings: list[str] = []
    if layout.rooms:
        return as_polygonal(unary_union([polygon_from_coords(r.polygon) for r in layout.rooms])), True, warnings
    if layout.walls:
        lines = [LineString([w.a, w.b]) for w in layout.walls]
        faces = list(shapely.get_parts(shapely.polygonize(lines)))
        if faces:
            interior = as_polygonal(unary_union(faces))
            walls_u = unary_union(list(wall_polys.values()))
            return as_polygonal(interior.difference(walls_u)), True, warnings
    pts = [p for w in layout.walls for p in (w.a, w.b)]
    for o in layout.objects:
        pts.extend(object_footprint(o).exterior.coords)
    warnings.append("floor_outline_missing")
    if len(pts) >= 3:
        hull = shapely.MultiPoint(pts).convex_hull.buffer(0.5, join_style="mitre")
        return as_polygonal(hull), False, warnings
    return EMPTY, False, warnings


def plan_geometry(layout: Layout, level_id: str | None = None) -> PlanGeometry:
    if level_id is None:
        level_id = layout.levels[0].id
    lay = layout.for_level(level_id) if len(layout.levels) > 1 else layout
    ends = _joined_ends(lay.walls)
    walls = {w.id: wall_polygon(w, *ends[w.id]) for w in lay.walls}
    wmap = lay.wall_map()
    gaps = [opening_polygon(op, wmap[op.wall_id]) for op in lay.openings if op.kind in ("door", "opening")]
    windows = [opening_polygon(op, wmap[op.wall_id], eps=0.0) for op in lay.openings if op.kind == "window"]
    door_gaps = as_polygonal(unary_union(gaps)) if gaps else EMPTY
    walls_u = as_polygonal(unary_union(list(walls.values()))) if walls else EMPTY
    # glass walls and railings still block walking; windows stay part of the solid wall
    walls_solid = as_polygonal(walls_u.difference(door_gaps)) if not door_gaps.is_empty else walls_u
    del windows

    floor, known, warnings = derive_floor(lay, walls)
    footprints = {o.id: object_footprint(o) for o in lay.objects}
    columns = {c.id: column_polygon(c) for c in lay.columns}
    blockers: list[BaseGeometry] = [footprints[o.id] for o in lay.objects if blocks_walking(o)]
    blockers += list(columns.values())
    blockers += [polygon_from_coords(z.polygon) for z in lay.zones if z.kind == "no_go"]
    blockers += [polygon_from_coords(s.polygon) for s in lay.stairs]
    obstacles = as_polygonal(unary_union(blockers)) if blockers else EMPTY

    walk = floor
    if not door_gaps.is_empty:
        # landings on both sides of every doorway: outside the building nothing else is modelled, and without
        # them the void beyond an exterior door would cap the doorway's clearance
        landings = [opening_landing(op, wmap[op.wall_id]) for op in lay.openings if op.kind in ("door", "opening")]
        walk = walk.union(door_gaps).union(unary_union(landings))
    if not walls_solid.is_empty:
        walk = walk.difference(walls_solid)
    if not obstacles.is_empty:
        walk = walk.difference(obstacles)
    return PlanGeometry(
        layout=lay, floor=floor, floor_known=known, walls=walls, walls_solid=walls_solid, door_gaps=door_gaps,
        footprints=footprints, obstacles=obstacles, walkable=as_polygonal(walk), columns=columns, warnings=warnings,
    )


def entrances(layout: Layout) -> list[tuple[str, tuple[float, float]]]:
    """Entrance positions: key points of kind entrance, else openings flagged entrance, else any exterior door."""
    pts = [(k.id, k.position) for k in layout.key_points if k.kind == "entrance"]
    if pts:
        return pts
    wmap = layout.wall_map()
    ops = [op for op in layout.openings if op.is_entrance]
    if not ops:
        ops = [op for op in layout.openings if op.kind == "door" and op.is_exit]
    if not ops:
        ops = [op for op in layout.openings if op.kind in ("door", "opening")]
    return [(op.id, opening_center(op, wmap[op.wall_id])) for op in ops if op.wall_id in wmap]


def exits(layout: Layout) -> list[tuple[Opening, tuple[float, float]]]:
    wmap = layout.wall_map()
    ops = [op for op in layout.openings if op.is_exit and op.kind in ("door", "opening")]
    if not ops:
        ops = [op for op in layout.openings if op.kind in ("door", "opening")]
    return [(op, opening_center(op, wmap[op.wall_id])) for op in ops if op.wall_id in wmap]


def seat_positions(o: LayoutObject) -> list[tuple[float, float]]:
    """Approximate seat (person) positions for capacity-bearing objects (used by sightlines and simulation)."""
    if o.seats <= 0:
        return []
    item = get_item(o.library_id)
    model = item.model if item else ""
    w, d, _ = o.size
    cx, cy = o.position
    cos_r, sin_r = math.cos(o.rotation), math.sin(o.rotation)

    def world(lx: float, ly: float) -> tuple[float, float]:
        return (cx + lx * cos_r - ly * sin_r, cy + lx * sin_r + ly * cos_r)

    if o.shape == "round" or model == "table_set_round":
        r = max(min(w, d) / 2 - 0.25, 0.1)
        return [world(r * math.cos(2 * math.pi * i / o.seats), r * math.sin(2 * math.pi * i / o.seats))
                for i in range(o.seats)]
    chairs = (o.attributes or {}).get("chairs") or (item.attributes.get("chairs") if item else None)
    if chairs and len(chairs) == 4 and sum(chairs) == o.seats:
        # chairs per side: [bottom(-y), right(+x), top(+y), left(-x)] using local axes; for 2-tops the long axis is y
        out = []
        n_b, n_r, n_t, n_l = chairs
        inset = 0.25
        for n, side in ((n_b, "b"), (n_r, "r"), (n_t, "t"), (n_l, "l")):
            for k in range(n):
                frac = (k + 0.5) / n - 0.5
                if side == "b":
                    out.append(world(frac * w, -d / 2 + inset))
                elif side == "t":
                    out.append(world(frac * w, d / 2 - inset))
                elif side == "r":
                    out.append(world(w / 2 - inset, frac * d))
                else:
                    out.append(world(-w / 2 + inset, frac * d))
        return out
    if o.seats == 1:
        return [(cx, cy)]
    if min(w, d) <= 1.2:
        # sofas, benches, booths, chair rows: seats spread along the longer local axis
        along_x = w >= d
        span = w if along_x else d
        return [world(((k + 0.5) / o.seats - 0.5) * span, 0.0) if along_x
                else world(0.0, ((k + 0.5) / o.seats - 0.5) * span) for k in range(o.seats)]
    # large sets without a chair map (lounges, workstations): seats spread around the perimeter
    inset = 0.3
    hw, hd = w / 2 - inset, d / 2 - inset
    perim = 4 * (hw + hd)
    out = []
    for k in range(o.seats):
        t = (k + 0.5) / o.seats * perim
        if t < 2 * hw:
            out.append(world(-hw + t, -hd))
        elif t < 2 * hw + 2 * hd:
            out.append(world(hw, -hd + (t - 2 * hw)))
        elif t < 4 * hw + 2 * hd:
            out.append(world(hw - (t - 2 * hw - 2 * hd), hd))
        else:
            out.append(world(-hw, hd - (t - 4 * hw - 2 * hd)))
    return out
