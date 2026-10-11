"""2D plan drawing shared by the plan PDF, the option report and PNG thumbnails.

``build_plan`` turns one level of a layout into a backend-neutral list of primitives in plan metres
(shapes, lines, arcs, text, dimensions, markers). Line widths and text sizes are in paper points, so a
drawing looks the same at 1:50 on A3 and in a 1600 px thumbnail. Two renderers consume the list:

* :func:`draw_plan_pdf` draws on a reportlab canvas through a :class:`Viewport` (vector output);
* :func:`render_plan_png` rasterises with Pillow (2x supersampled for anti-aliasing).

What is drawn: floor, zones (translucent, dashed outline, name), stairs, objects (table sets with their
chairs, round sets, chair rows, plain footprints), columns, walls as poche (walls, partitions, glass,
railings) cut at openings, door leaves with swing arcs, sliding panels, window symbols, passages with
dashed headers, exit tags, key points, labels and (for PDFs) dimension strings.
"""
from __future__ import annotations

import io
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from PIL import Image, ImageDraw
import shapely
from shapely import affinity
from shapely.geometry import MultiPolygon, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.strtree import STRtree

from ..geometry.shapes import (
    HEADROOM, as_polygonal, column_polygon, object_footprint, opening_interval, plan_geometry, polygon_from_coords,
)
from ..library.catalog import category_props, get_item
from ..schemas.layout import Layout, LayoutObject, Opening
from ._common import RGB, darken, luminance, mix, object_color, parse_color, zone_color
from ._walls import (
    WallOutline, exterior_side, resolve_outlines, solid_pieces, swing_side, wall_bands,
)
from .fonts import pdf_font_names, pil_font, safe_text

__all__ = [
    "Arc", "Dim", "LegendEntry", "Line", "Mark", "PlanDrawing", "Shape", "Text", "Viewport", "build_plan",
    "draw_legend_symbol", "draw_plan_pdf", "fit_viewport", "render_plan_png",
]

Pt = tuple[float, float]
RGBA = tuple[float, float, float, float]
MM = 72.0 / 25.4  # points per millimetre

BLACK: RGBA = (0.0, 0.0, 0.0, 1.0)
WHITE: RGBA = (1.0, 1.0, 1.0, 1.0)
WALL_FILL: RGBA = (0.17, 0.17, 0.17, 1.0)
PARTITION_FILL: RGBA = (0.42, 0.42, 0.42, 1.0)
GLASS_FILL: RGBA = (0.84, 0.92, 0.96, 1.0)
GLASS_STROKE: RGBA = (0.22, 0.50, 0.68, 1.0)
RAILING_STROKE: RGBA = (0.33, 0.33, 0.33, 1.0)
COLUMN_FILL: RGBA = (0.24, 0.24, 0.24, 1.0)
FLOOR_FILL: RGBA = (0.985, 0.978, 0.965, 1.0)
OBJECT_STROKE: RGBA = (0.25, 0.25, 0.25, 1.0)
DOOR_STROKE: RGBA = (0.12, 0.12, 0.12, 1.0)
DIM_COLOR: RGBA = (0.2, 0.2, 0.2, 1.0)
KEYPOINT_COLOR: RGBA = (0.76, 0.09, 0.36, 1.0)
EXIT_COLOR: RGBA = (0.13, 0.49, 0.2, 1.0)
HIGHLIGHT: RGBA = (1.0, 0.43, 0.0, 1.0)
STAIR_FILL: RGBA = (0.94, 0.93, 0.91, 1.0)
TEXT_COLOR: RGBA = (0.15, 0.15, 0.15, 1.0)


def rgba(rgb: RGB, alpha: float = 1.0) -> RGBA:
    return (rgb[0], rgb[1], rgb[2], alpha)


# --------------------------------------------------------------------------------------------------------------
# primitives
# --------------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Shape:
    """Polygon with optional holes (``rings[0]`` exterior); filled with the even-odd rule."""

    rings: list[list[Pt]]
    fill: RGBA | None = None
    stroke: RGBA | None = None
    width: float = 0.5                      # points
    dash: tuple[float, ...] | None = None   # points


@dataclass(slots=True)
class Line:
    points: list[Pt]
    stroke: RGBA = BLACK
    width: float = 0.5
    dash: tuple[float, ...] | None = None


@dataclass(slots=True)
class Arc:
    center: Pt
    radius: float        # metres
    start: float         # radians, counter-clockwise from +x (plan orientation)
    sweep: float         # radians, signed
    stroke: RGBA = BLACK
    width: float = 0.3
    dash: tuple[float, ...] | None = None


@dataclass(slots=True)
class Text:
    pos: Pt
    text: str
    size: float = 6.0                       # points
    color: RGBA = TEXT_COLOR
    anchor: Literal["middle", "start", "end"] = "middle"
    angle: float = 0.0                      # radians, plan orientation
    bold: bool = False
    halo: bool = True
    fit: float | None = None                # shrink to fit this width (metres)
    min_size: float = 4.0
    droppable: bool = False                 # skip when it cannot fit even at ``min_size``
    offset: Pt = (0.0, 0.0)                 # extra paper offset (points, plan orientation: +y = up)


@dataclass(slots=True)
class Dim:
    """Aligned dimension between ``p1`` and ``p2``; the dimension line sits ``offset_m`` metres plus
    ``offset_pt`` points to the left of p1→p2 (negative = right)."""

    p1: Pt
    p2: Pt
    text: str
    offset_m: float = 0.0
    offset_pt: float = 7 * MM
    size: float = 6.0
    color: RGBA = DIM_COLOR
    width: float = 0.3


@dataclass(slots=True)
class Mark:
    pos: Pt
    size: float = 2.4          # radius in points
    color: RGBA = KEYPOINT_COLOR


Item = Shape | Line | Arc | Text | Dim | Mark


@dataclass(frozen=True)
class LegendEntry:
    key: str                   # wall, partition, glass, railing, door, window, opening, column, stair, ...
    label: str
    color: RGB | None = None


@dataclass
class PlanDrawing:
    items: list[Item]
    bounds: tuple[float, float, float, float]          # plan metres (min x, min y, max x, max y)
    margins_pt: tuple[float, float, float, float]      # paper room needed around bounds (left, bottom, right, top)
    legend: list[LegendEntry] = field(default_factory=list)
    level_id: str = "L0"

    @property
    def width_m(self) -> float:
        return self.bounds[2] - self.bounds[0]

    @property
    def height_m(self) -> float:
        return self.bounds[3] - self.bounds[1]


# --------------------------------------------------------------------------------------------------------------
# geometry helpers
# --------------------------------------------------------------------------------------------------------------


def _polys(g: BaseGeometry | None) -> list[Polygon]:
    if g is None or g.is_empty:
        return []
    g = as_polygonal(g)
    if isinstance(g, Polygon):
        return [g] if not g.is_empty else []
    if isinstance(g, MultiPolygon):
        return [p for p in g.geoms if not p.is_empty]
    return []


def _rings(p: Polygon) -> list[list[Pt]]:
    return [list(p.exterior.coords)[:-1]] + [list(r.coords)[:-1] for r in p.interiors]


def _shapes(g: BaseGeometry | None, **style: Any) -> list[Shape]:
    return [Shape(_rings(p), **style) for p in _polys(g)]


def _ellipse(cx: float, cy: float, rx: float, ry: float, n: int = 40) -> list[Pt]:
    return [(cx + rx * math.cos(2 * math.pi * i / n), cy + ry * math.sin(2 * math.pi * i / n)) for i in range(n)]


def _local_to_plan(o: LayoutObject, pts: Iterable[Pt]) -> list[Pt]:
    c, s = math.cos(o.rotation), math.sin(o.rotation)
    x0, y0 = o.position
    return [(x0 + c * x - s * y, y0 + s * x + c * y) for x, y in pts]


def _rect(x0: float, y0: float, x1: float, y1: float) -> list[Pt]:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def _merge_bounds(acc: list[float] | None, b: Sequence[float]) -> list[float]:
    if acc is None:
        return list(b)
    return [min(acc[0], b[0]), min(acc[1], b[1]), max(acc[2], b[2]), max(acc[3], b[3])]


# --------------------------------------------------------------------------------------------------------------
# object symbols
# --------------------------------------------------------------------------------------------------------------


def _object_items(o: LayoutObject, fill: RGBA, stroke: RGBA, width: float,
                  dash: tuple[float, ...] | None) -> list[Item]:
    item = get_item(o.library_id)
    model = item.model if item else ""
    attrs: dict[str, Any] = {**(item.attributes if item else {}), **(o.attributes or {})}
    w, d, _ = o.size
    sx = w / item.size[0] if item and item.size[0] > 0 else 1.0
    sy = d / item.size[1] if item and item.size[1] > 0 else 1.0
    chair_fill = mix(fill[:3], (1.0, 1.0, 1.0), 0.45)
    chair_style = {"fill": rgba(chair_fill, fill[3]), "stroke": stroke, "width": width * 0.8, "dash": dash}
    body = {"fill": fill, "stroke": stroke, "width": width, "dash": dash}
    out: list[Item] = []
    table = attrs.get("table")
    chairs = attrs.get("chairs")

    if (model.startswith("table_set_rect") or model == "bench_desk") and isinstance(table, (list, tuple)) \
            and len(table) == 2 and isinstance(chairs, (list, tuple)) and len(chairs) == 4:
        tw, td = min(float(table[0]) * sx, w), min(float(table[1]) * sy, d)
        gap = 0.04
        for n_chairs, side in zip(chairs, ("b", "r", "t", "l")):
            n_chairs = int(n_chairs)
            if n_chairs <= 0:
                continue
            along = tw if side in ("b", "t") else td
            room = ((d - td) / 2 if side in ("b", "t") else (w - tw) / 2) - gap
            if room < 0.12:
                continue
            cd = min(0.45, room)
            cw = min(0.45, along / n_chairs * 0.85)
            for k in range(n_chairs):
                t = (k + 0.5) / n_chairs * along - along / 2
                if side == "b":
                    r = _rect(t - cw / 2, -td / 2 - gap - cd, t + cw / 2, -td / 2 - gap)
                elif side == "t":
                    r = _rect(t - cw / 2, td / 2 + gap, t + cw / 2, td / 2 + gap + cd)
                elif side == "r":
                    r = _rect(tw / 2 + gap, t - cw / 2, tw / 2 + gap + cd, t + cw / 2)
                else:
                    r = _rect(-tw / 2 - gap - cd, t - cw / 2, -tw / 2 - gap, t + cw / 2)
                out.append(Shape([_local_to_plan(o, r)], **chair_style))
        out.append(Shape([_local_to_plan(o, _rect(-tw / 2, -td / 2, tw / 2, td / 2))], **body))
        return out

    if model == "table_set_round" and o.seats > 0:
        tw = float(table[0]) * min(sx, sy) if isinstance(table, (list, tuple)) and table else min(w, d) * 0.55
        rt = min(tw / 2, min(w, d) / 2 - 0.1)
        rx_scale, ry_scale = (w / max(min(w, d), 1e-6), d / max(min(w, d), 1e-6))
        cd = min(0.45, max(0.18, min(w, d) / 2 - rt - 0.06))
        rc = rt + 0.04 + cd / 2
        cw = min(0.42, 2 * math.pi * rc / o.seats * 0.75)
        for k in range(o.seats):
            phi = 2 * math.pi * k / o.seats
            sq = affinity.rotate(box(-cd / 2, -cw / 2, cd / 2, cw / 2), phi, origin=(0, 0), use_radians=True)
            sq = affinity.translate(sq, rc * math.cos(phi) * rx_scale, rc * math.sin(phi) * ry_scale)
            out.append(Shape([_local_to_plan(o, list(sq.exterior.coords)[:-1])], **chair_style))
        out.append(Shape([_local_to_plan(o, _ellipse(0, 0, rt * rx_scale, rt * ry_scale))], **body))
        return out

    if model == "chair_row":
        n = int(chairs) if isinstance(chairs, (int, float)) and chairs else max(o.seats, 1)
        slot = w / n
        cw, cd = slot * 0.85, d * 0.85
        for k in range(n):
            cx = -w / 2 + (k + 0.5) * slot
            out.append(Shape([_local_to_plan(o, _rect(cx - cw / 2, -cd / 2, cx + cw / 2, cd / 2))], **chair_style))
        return out

    if o.shape == "round":
        out.append(Shape([_local_to_plan(o, _ellipse(0, 0, w / 2, d / 2))], **body))
    else:
        out.append(Shape([_local_to_plan(o, _rect(-w / 2, -d / 2, w / 2, d / 2))], **body))
    return out


# --------------------------------------------------------------------------------------------------------------
# openings
# --------------------------------------------------------------------------------------------------------------


def _door_items(op: Opening, outline: WallOutline, floor: BaseGeometry) -> tuple[list[Item], list[float]]:
    """Leaf lines + swing arcs (or sliding panels / passage headers) and the bounds they cover."""
    w = outline.wall
    f = outline.frame
    h = outline.half
    s0, s1 = opening_interval(op, w)
    width = s1 - s0
    mid = (s0 + s1) / 2
    items: list[Item] = []
    pts: list[Pt] = []
    swing = op.swing if op.kind == "door" else "none"
    if swing in ("in", "out", "double"):
        side = swing_side(f, mid, h, floor, "out" if swing == "out" else "in")
        n_face = side * h
        leaves = [(s0, width, 1.0)] if swing != "double" else [(s0, width / 2, 1.0), (s1, width / 2, -1.0)]
        for hinge_s, leaf, direction in leaves:
            hinge = f.at(hinge_s, n_face)
            open_end = f.at(hinge_s, n_face + side * leaf)
            closed = f.at(hinge_s + direction * leaf, n_face)
            items.append(Line([hinge, open_end], DOOR_STROKE, 0.6))
            a0 = math.atan2(open_end[1] - hinge[1], open_end[0] - hinge[0])
            a1 = math.atan2(closed[1] - hinge[1], closed[0] - hinge[0])
            sweep = (a1 - a0 + math.pi) % (2 * math.pi) - math.pi
            items.append(Arc(hinge, leaf, a0, sweep, DOOR_STROKE, 0.3))
            pts += [hinge, open_end, closed, f.at(hinge_s + direction * leaf, n_face + side * leaf)]
    elif swing == "sliding":
        panel = 0.035
        overlap = width * 0.55
        for a, b, n0 in ((s0, s0 + overlap, -panel * 1.2), (s1 - overlap, s1, panel * 0.2)):
            r = [f.at(a, n0), f.at(b, n0), f.at(b, n0 + panel), f.at(a, n0 + panel)]
            items.append(Shape([r], fill=WHITE, stroke=DOOR_STROKE, width=0.45))
        pts += [f.at(s0, -h), f.at(s1, h)]
    else:  # passage / opening without a leaf: dashed header lines on both faces
        for n in (-h, h):
            items.append(Line([f.at(s0, n), f.at(s1, n)], DOOR_STROKE, 0.3, dash=(2.0, 1.5)))
        pts += [f.at(s0, -h), f.at(s1, h)]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return items, [min(xs), min(ys), max(xs), max(ys)]


def _window_items(op: Opening, outline: WallOutline) -> list[Item]:
    f = outline.frame
    h = outline.half
    s0, s1 = opening_interval(op, outline.wall)
    out: list[Item] = [Shape([[f.at(s0, -h), f.at(s1, -h), f.at(s1, h), f.at(s0, h)]], fill=WHITE,
                             stroke=DOOR_STROKE, width=0.35)]
    out.append(Line([f.at(s0, 0.0), f.at(s1, 0.0)], DOOR_STROKE, 0.35))
    if h > 0.06:
        for n in (-h * 0.35, h * 0.35):
            out.append(Line([f.at(s0, n), f.at(s1, n)], GLASS_STROKE, 0.2))
    return out


# --------------------------------------------------------------------------------------------------------------
# builder
# --------------------------------------------------------------------------------------------------------------


def build_plan(layout: Layout, *, level_id: str | None = None, show_zones: bool = True, show_labels: bool = True,
               show_dimensions: bool = False, show_key_points: bool = True, show_room_names: bool = True,
               highlight_ids: Iterable[str] | None = None, tags: dict[str, str] | None = None) -> PlanDrawing:
    """Primitives for one level of ``layout`` (default: the first level).

    Args:
        show_dimensions: add dimension strings (overall room extents, exterior wall lengths, door widths).
        highlight_ids: element ids (objects, walls, zones, columns, openings) drawn in the highlight colour.
        tags: object id → short tag (e.g. schedule letter) shown on unlabelled objects.
    """
    level_id = level_id or layout.levels[0].id
    lay = layout.for_level(level_id) if len(layout.levels) > 1 else layout
    geo = plan_geometry(layout, level_id)
    hl = set(highlight_ids or ())
    tags = tags or {}
    items: list[Item] = []
    labels: list[Item] = []
    legend: dict[str, LegendEntry] = {}
    bounds: list[float] | None = None

    outlines = resolve_outlines(lay.walls)
    by_wall: dict[str, list[Opening]] = {}
    for op in lay.openings:
        by_wall.setdefault(op.wall_id, []).append(op)
    wall_pieces: dict[str, list[Polygon]] = {}
    for w in lay.walls:
        wall_pieces[w.id] = solid_pieces(outlines[w.id], wall_bands(outlines[w.id], by_wall.get(w.id, [])))
    wall_union = unary_union([o.polygon() for o in outlines.values()]) if outlines else Polygon()
    floor = geo.floor
    building = unary_union([floor, wall_union]) if not wall_union.is_empty else floor
    for g in (floor, wall_union):
        if g is not None and not g.is_empty:
            bounds = _merge_bounds(bounds, g.bounds)

    # floor
    items += _shapes(floor, fill=FLOOR_FILL)

    # door symbols first: their swing areas are kept free of zone labels
    wmap = {w.id: w for w in lay.walls}
    door_syms: dict[str, tuple[list[Item], list[float]]] = {}
    for op in lay.openings:
        if op.kind != "window" and op.wall_id in wmap:
            door_syms[op.id] = _door_items(op, outlines[op.wall_id], floor)

    # zones
    fps = geo.footprints
    footprints = [fps[o.id] if o.id in fps else object_footprint(o) for o in lay.objects
                  if not category_props(o.category).overlay]
    label_obstacles = footprints + [box(*b).buffer(0.5) for _, b in door_syms.values()]
    label_obstacles += [Point(kp.position).buffer(0.35) for kp in lay.key_points] if show_key_points else []
    if show_zones:
        for z in lay.zones:
            poly = as_polygonal(polygon_from_coords(z.polygon))
            if poly.is_empty:
                continue
            c = zone_color(z)
            strong = z.id in hl
            items += _shapes(poly, fill=rgba(c, 0.30 if strong else 0.14), stroke=rgba(c, 1.0),
                             width=1.0 if strong else 0.6, dash=None if strong else (4.0, 2.0))
            bounds = _merge_bounds(bounds, poly.bounds)
            if show_labels:
                label_rgb = darken(c, 0.45) if luminance(c) > 0.35 else c
                zx0, _, zx1, _ = poly.bounds
                labels.append(Text(_free_label_point(poly, label_obstacles), z.name, size=7.0,
                                   color=rgba(label_rgb), bold=True, fit=(zx1 - zx0) * 0.9, min_size=5.0))
            legend.setdefault(f"zone:{z.kind}:{z.name}", LegendEntry("zone", z.name, c))

    # stairs
    for st in lay.stairs:
        poly = as_polygonal(polygon_from_coords(st.polygon))
        if poly.is_empty:
            continue
        items += _shapes(poly, fill=STAIR_FILL, stroke=OBJECT_STROKE, width=0.5)
        bounds = _merge_bounds(bounds, poly.bounds)
        dvec = (math.cos(st.direction), math.sin(st.direction))
        coords = [c for p in _polys(poly) for c in p.exterior.coords]
        proj = [c[0] * dvec[0] + c[1] * dvec[1] for c in coords]
        t0, t1 = min(proj), max(proj)
        cen = poly.centroid
        cproj = cen.x * dvec[0] + cen.y * dvec[1]
        span = max(poly.bounds[2] - poly.bounds[0], poly.bounds[3] - poly.bounds[1]) + 1.0
        for k in range(1, max(st.steps, 1)):
            t = t0 + (t1 - t0) * k / st.steps
            px, py = cen.x + dvec[0] * (t - cproj), cen.y + dvec[1] * (t - cproj)
            seg = poly.intersection(_cross_line(px, py, dvec, span))
            for part in getattr(seg, "geoms", [seg]):
                if part.geom_type == "LineString" and not part.is_empty:
                    items.append(Line(list(part.coords), OBJECT_STROKE, 0.25))
        a = (cen.x + dvec[0] * (t0 - cproj + (t1 - t0) * 0.1), cen.y + dvec[1] * (t0 - cproj + (t1 - t0) * 0.1))
        b = (cen.x + dvec[0] * (t1 - cproj - (t1 - t0) * 0.1), cen.y + dvec[1] * (t1 - cproj - (t1 - t0) * 0.1))
        items.append(Line([a, b], OBJECT_STROKE, 0.45))
        head = 0.25
        for sgn in (1, -1):
            ang = st.direction + math.pi + sgn * math.radians(25)
            items.append(Line([b, (b[0] + head * math.cos(ang), b[1] + head * math.sin(ang))], OBJECT_STROKE, 0.45))
        if show_labels:
            labels.append(Text(a, "UP", size=5.0, color=TEXT_COLOR, bold=True, offset=(0.0, -5.0)))
        legend.setdefault("stair", LegendEntry("stair", "Stairs"))

    # objects (floor finishes first, then by elevation so overhead items are drawn last)
    def obj_order(o: LayoutObject) -> tuple[int, float]:
        return (0 if o.category == "floor_finish" else 1, o.elevation)

    any_objects = False
    for o in sorted(lay.objects, key=obj_order):
        c = object_color(o)
        overhead = o.elevation >= HEADROOM
        is_finish = o.category == "floor_finish"
        if o.id in hl:
            fill, stroke, width = rgba(mix(c, (1.0, 0.72, 0.3), 0.6)), HIGHLIGHT, 1.2
        elif is_finish:
            fill, stroke, width = rgba(c, 0.22), rgba(darken(c, 0.3)), 0.4
        else:
            fill, stroke, width = rgba(mix(c, (1.0, 1.0, 1.0), 0.55)), OBJECT_STROKE, 0.4
        dash = (2.5, 1.5) if (overhead or is_finish) else None
        if overhead:
            fill = rgba(fill[:3], 0.0)
        items += _object_items(o, fill, stroke, width, dash)
        fp = fps[o.id] if o.id in fps else object_footprint(o)
        bounds = _merge_bounds(bounds, fp.bounds)
        any_objects = True
        if show_labels:
            text = (o.label or "").strip() or tags.get(o.id, "")
            if text:
                minx, miny, maxx, maxy = fp.bounds
                if is_finish:  # floor finishes usually carry a zone label in the middle: use a corner
                    w_, d_, _ = o.size
                    corner = _local_to_plan(o, [(-w_ / 2, d_ / 2)])[0]
                    labels.append(Text(corner, text, size=5.0, anchor="start", offset=(3.0, -5.0),
                                       fit=max(maxx - minx, 0.3) * 0.9, min_size=3.6, droppable=True))
                else:
                    labels.append(Text(o.position, text, size=5.5, fit=max(maxx - minx, 0.3) * 0.95,
                                       min_size=3.6, droppable=not bool(o.label)))
    if any_objects:
        legend.setdefault("object", LegendEntry("object", "Furniture / equipment"))

    # columns
    for col in lay.columns:
        poly = column_polygon(col)
        style_fill = rgba(mix(HIGHLIGHT[:3], (0.2, 0.2, 0.2), 0.3)) if col.id in hl else COLUMN_FILL
        items += _shapes(poly, fill=style_fill, stroke=BLACK, width=0.4)
        bounds = _merge_bounds(bounds, poly.bounds)
        legend.setdefault("column", LegendEntry("column", "Column"))

    # walls (poche), per kind
    kinds: dict[str, list[Polygon]] = {"wall": [], "partition": [], "glass": [], "railing": []}
    for w in lay.walls:
        kinds.setdefault(w.kind, []).extend(wall_pieces[w.id])
    solid_walls = unary_union(kinds["wall"]) if kinds["wall"] else Polygon()
    if not solid_walls.is_empty:
        items += _shapes(solid_walls, fill=WALL_FILL, stroke=BLACK, width=0.6)
        legend.setdefault("wall", LegendEntry("wall", "Wall"))
    if kinds["partition"]:
        part = unary_union(kinds["partition"])
        if not solid_walls.is_empty:
            part = part.difference(solid_walls)
        items += _shapes(part, fill=PARTITION_FILL, stroke=BLACK, width=0.45)
        legend.setdefault("partition", LegendEntry("partition", "Partition"))
    if kinds["glass"]:
        items += _shapes(unary_union(kinds["glass"]), fill=GLASS_FILL, stroke=GLASS_STROKE, width=0.45)
        for w in lay.walls:
            if w.kind != "glass":
                continue
            o = outlines[w.id]
            for piece in wall_pieces[w.id]:
                ss = [o.frame.ux * (x - o.frame.ax) + o.frame.uy * (y - o.frame.ay) for x, y in piece.exterior.coords]
                items.append(Line([o.to_plan(min(ss), 0.0), o.to_plan(max(ss), 0.0)], GLASS_STROKE, 0.3))
        legend.setdefault("glass", LegendEntry("glass", "Glass wall"))
    if kinds["railing"]:
        items += _shapes(unary_union(kinds["railing"]), fill=None, stroke=RAILING_STROKE, width=0.4)
        for w in lay.walls:
            if w.kind == "railing":
                items.append(Line([w.a, w.b], RAILING_STROKE, 0.3, dash=(3.0, 1.5)))
        legend.setdefault("railing", LegendEntry("railing", "Railing"))
    for w in lay.walls:
        if w.id in hl:
            items += _shapes(outlines[w.id].polygon(), fill=None, stroke=HIGHLIGHT, width=1.4)

    # openings
    for op in lay.openings:
        w = wmap.get(op.wall_id)
        if w is None:
            continue
        o = outlines[w.id]
        if op.kind == "window":
            items += _window_items(op, o)
            legend.setdefault("window", LegendEntry("window", "Window"))
        else:
            sym, b = door_syms[op.id]
            items += sym
            bounds = _merge_bounds(bounds, b)
            if op.kind == "door" and op.swing == "sliding":
                legend.setdefault("sliding", LegendEntry("sliding", "Sliding door"))
            elif op.kind == "door" and op.swing in ("in", "out", "double"):
                legend.setdefault("door", LegendEntry("door", "Door (swing)"))
            else:
                legend.setdefault("opening", LegendEntry("opening", "Opening / passage"))
        if op.id in hl:
            s0, s1 = opening_interval(op, w)
            h = o.half + 0.05
            items.append(Shape([[o.frame.at(s0, -h), o.frame.at(s1, -h), o.frame.at(s1, h), o.frame.at(s0, h)]],
                               stroke=HIGHLIGHT, width=1.2))
        if (op.is_exit or op.is_entrance) and op.kind != "window" and show_labels:
            s0, s1 = opening_interval(op, w)
            mid = (s0 + s1) / 2
            left_in = building.covers(Point(o.frame.at(mid, o.half + 0.3)))
            right_in = building.covers(Point(o.frame.at(mid, -(o.half + 0.3))))
            out_side = -1 if left_in and not right_in else (1 if right_in and not left_in else 0)
            if out_side == 0:
                continue
            # outside the building normally; inside (where the exit sign hangs) when dimension strings
            # occupy the outside of the walls
            tag_side = -out_side if show_dimensions else out_side
            reach = o.half
            dim_side = out_side  # side of the door-width dimension (see _dimensions)
            if op.kind == "door" and op.swing in ("in", "out", "double"):
                leaf_side = swing_side(o.frame, mid, o.half, floor, "out" if op.swing == "out" else "in")
                dim_side = -leaf_side
                if leaf_side == tag_side:  # the leaf swings to the tag side: put the tag beyond it
                    reach += (s1 - s0) / (2 if op.swing == "double" else 1)
            pos = o.frame.at(mid, tag_side * (reach + 0.05))
            word = "ENTRY / EXIT" if (op.is_exit and op.is_entrance) else ("EXIT" if op.is_exit else "ENTRY")
            gap = 6.0 + (6.0 * MM if show_dimensions and dim_side == tag_side else 0.0)
            off = (o.frame.nx * tag_side * gap, o.frame.ny * tag_side * gap)
            labels.append(Text(pos, word, size=5.5, color=EXIT_COLOR, bold=True, offset=off))
            bounds = _merge_bounds(bounds, (pos[0], pos[1], pos[0], pos[1]))
            legend.setdefault("exit", LegendEntry("exit", "Exit / entrance"))

    # key points
    if show_key_points:
        for kp in lay.key_points:
            items.append(Mark(kp.position))
            if show_labels:
                labels.append(Text(kp.position, kp.name, size=5.0, color=KEYPOINT_COLOR, anchor="start",
                                   offset=(4.0, 0.0)))
            bounds = _merge_bounds(bounds, (*kp.position, *kp.position))
        if lay.key_points:
            legend.setdefault("key_point", LegendEntry("key_point", "Key point"))

    # room names (only meaningful with several rooms)
    if show_labels and show_room_names and len(lay.rooms) > 1:
        for r in lay.rooms:
            poly = as_polygonal(polygon_from_coords(r.polygon))
            if poly.is_empty:
                continue
            rp = poly.representative_point()
            labels.append(Text((rp.x, rp.y), r.name, size=7.5, color=(0.35, 0.35, 0.35, 1.0), offset=(0.0, -10.0)))

    items += labels

    # dimensions
    margins = (4 * MM, 4 * MM, 4 * MM, 4 * MM)
    if show_dimensions and bounds is not None:
        items += _dimensions(lay, outlines, floor, building, wall_union, by_wall, bounds)
        margins = (20 * MM, 20 * MM, 12 * MM, 12 * MM)
    if bounds is None:
        bounds = [0.0, 0.0, 1.0, 1.0]
    if bounds[2] - bounds[0] < 1e-6:
        bounds[2] = bounds[0] + 1.0
    if bounds[3] - bounds[1] < 1e-6:
        bounds[3] = bounds[1] + 1.0
    order = ["wall", "partition", "glass", "railing", "column", "door", "sliding", "window", "opening", "stair",
             "object", "exit", "key_point"]
    entries = [legend[k] for k in order if k in legend] + [v for k, v in legend.items() if k.startswith("zone:")]
    return PlanDrawing(items, (bounds[0], bounds[1], bounds[2], bounds[3]), margins, entries, level_id)


def _free_label_point(area: BaseGeometry, obstacles: Sequence[BaseGeometry]) -> Pt:
    """Label anchor inside ``area`` as far as possible from its edges and from the obstacles in it."""
    region = area
    hits: list[BaseGeometry] = []
    if obstacles:
        tree = STRtree(list(obstacles))
        hits = [obstacles[int(k)] for k in tree.query(area, predicate="intersects")]
    if hits:
        free = as_polygonal(area.difference(unary_union(hits)))
        if not free.is_empty and free.area > 0.05 * area.area:
            region = free
    parts = _polys(region)
    if not parts:
        rp = area.representative_point()
        return (rp.x, rp.y)
    target = max(parts, key=lambda p: p.area)
    try:
        if hasattr(shapely, "maximum_inscribed_circle"):
            centre = shapely.get_point(shapely.maximum_inscribed_circle(target, 0.02), 0)
        else:  # pragma: no cover - shapely < 2.1
            from shapely.ops import polylabel

            centre = polylabel(target, 0.02)
        return (centre.x, centre.y)
    except Exception:  # noqa: BLE001 - degenerate geometry: fall back to a point surely inside
        rp = target.representative_point()
        return (rp.x, rp.y)


def _cross_line(px: float, py: float, dvec: Pt, span: float) -> BaseGeometry:
    from shapely.geometry import LineString

    nx, ny = -dvec[1], dvec[0]
    return LineString([(px - nx * span, py - ny * span), (px + nx * span, py + ny * span)])


def _dimensions(lay: Layout, outlines: dict[str, WallOutline], floor: BaseGeometry, building: BaseGeometry,
                wall_union: BaseGeometry, by_wall: dict[str, list[Opening]], bounds: Sequence[float]) -> list[Item]:
    dims: list[Item] = []
    # each exterior wall: centre-line length, outside the wall
    for w in lay.walls:
        o = outlines[w.id]
        side = exterior_side(o, building)
        if side == 0:
            continue
        dims.append(Dim(w.a, w.b, f"{w.length:.2f}", offset_m=side * o.half, offset_pt=side * 7 * MM))
    # door / passage widths, on the side away from the swing
    for w in lay.walls:
        o = outlines[w.id]
        for op in by_wall.get(w.id, []):
            if op.kind == "window":
                continue
            s0, s1 = opening_interval(op, w)
            mid = (s0 + s1) / 2
            if op.kind == "door" and op.swing in ("in", "out", "double"):
                side = -swing_side(o.frame, mid, o.half, floor, "out" if op.swing == "out" else "in")
            else:
                side = exterior_side(o, building) or 1
            p1, p2 = o.frame.at(s0, 0.0), o.frame.at(s1, 0.0)
            dims.append(Dim(p1, p2, f"{s1 - s0:.2f}", offset_m=side * o.half, offset_pt=side * 3.2 * MM, size=5.5))
    # overall extents of the floor (clear room dimensions), bottom and left of everything
    src = floor if floor is not None and not floor.is_empty else wall_union
    if src is not None and not src.is_empty:
        fx0, fy0, fx1, fy1 = src.bounds
        bx0, by0 = bounds[0], bounds[1]
        if fx1 - fx0 > 0.05:
            dims.append(Dim((fx0, by0), (fx1, by0), f"{fx1 - fx0:.2f}", offset_m=0.0, offset_pt=-14 * MM))
        if fy1 - fy0 > 0.05:
            dims.append(Dim((bx0, fy0), (bx0, fy1), f"{fy1 - fy0:.2f}", offset_m=0.0, offset_pt=14 * MM))
    return dims


# --------------------------------------------------------------------------------------------------------------
# viewport
# --------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Viewport:
    """Maps plan metres to paper units: ``k`` units per metre, plan point (cx, cy) → paper (px, py)."""

    k: float
    cx: float
    cy: float
    px: float
    py: float
    flip_y: bool = False

    def __call__(self, x: float, y: float) -> Pt:
        if self.flip_y:
            return (self.px + (x - self.cx) * self.k, self.py - (y - self.cy) * self.k)
        return (self.px + (x - self.cx) * self.k, self.py + (y - self.cy) * self.k)

    def vec(self, dx: float, dy: float) -> Pt:
        """Direction (plan orientation) → paper direction."""
        return (dx, -dy) if self.flip_y else (dx, dy)


def scale_k(denominator: float) -> float:
    """Points per metre at 1:denominator."""
    return 1000.0 * MM / denominator


def fit_viewport(drawing: PlanDrawing, x: float, y: float, width: float, height: float, *,
                 denominator: float | None = None, flip_y: bool = False) -> Viewport:
    """Centre the drawing in a box (paper units). With ``denominator`` the scale is fixed (1:denominator)."""
    ml, mb, mr, mt = drawing.margins_pt
    if denominator is not None:
        k = scale_k(denominator)
    else:
        k = min((width - ml - mr) / max(drawing.width_m, 1e-6), (height - mb - mt) / max(drawing.height_m, 1e-6))
        k = max(k, 1e-6)
    bx0, by0, bx1, by1 = drawing.bounds
    cx, cy = (bx0 + bx1) / 2, (by0 + by1) / 2
    # centre the drawing including its asymmetric margins
    px = x + ml + (width - ml - mr) / 2
    if flip_y:
        py = y + mt + (height - mb - mt) / 2
    else:
        py = y + mb + (height - mb - mt) / 2
    return Viewport(k, cx, cy, px, py, flip_y)


# --------------------------------------------------------------------------------------------------------------
# shared paper-space geometry
# --------------------------------------------------------------------------------------------------------------


def _arc_points(it: Arc, n: int | None = None) -> list[Pt]:
    n = n or max(8, int(abs(it.sweep) / (math.pi / 2) * 24))
    return [(it.center[0] + it.radius * math.cos(it.start + it.sweep * i / n),
             it.center[1] + it.radius * math.sin(it.start + it.sweep * i / n)) for i in range(n + 1)]


@dataclass
class _DimGeom:
    lines: list[list[Pt]]   # paper units
    text_center: Pt         # paper units; the text is centred here on the far side of the dimension line
    text_angle: float       # radians, visual counter-clockwise (same convention as Text.angle)


def _dim_geometry(it: Dim, vp: Viewport, upt: float = 1.0) -> _DimGeom | None:
    """Dimension lines in paper units; ``upt`` = paper units per point (1 for PDF, pixels/pt for rasters)."""
    P1, P2 = vp(*it.p1), vp(*it.p2)
    dx, dy = it.p2[0] - it.p1[0], it.p2[1] - it.p1[1]
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return None
    ux, uy = dx / length, dy / length
    off = it.offset_m * vp.k + it.offset_pt * upt
    sgn = 1.0 if off >= 0 else -1.0
    U = vp.vec(ux, uy)
    N = vp.vec(-uy, ux)
    D1 = (P1[0] + N[0] * off, P1[1] + N[1] * off)
    D2 = (P2[0] + N[0] * off, P2[1] + N[1] * off)
    gap, over, tick, ext = 1.5 * upt, 2.0 * upt, 1.8 * upt, 1.5 * upt
    lines: list[list[Pt]] = []
    if abs(off) > gap + 0.5 * upt:
        for P, D in ((P1, D1), (P2, D2)):
            lines.append([(P[0] + N[0] * sgn * gap, P[1] + N[1] * sgn * gap),
                          (D[0] + N[0] * sgn * over, D[1] + N[1] * sgn * over)])
    lines.append([(D1[0] - U[0] * ext, D1[1] - U[1] * ext), (D2[0] + U[0] * ext, D2[1] + U[1] * ext)])
    # architectural ticks (45 degrees)
    tx, ty = (U[0] + N[0]) * tick / math.sqrt(2), (U[1] + N[1]) * tick / math.sqrt(2)
    for D in (D1, D2):
        lines.append([(D[0] - tx, D[1] - ty), (D[0] + tx, D[1] + ty)])
    mid = ((D1[0] + D2[0]) / 2, (D1[1] + D2[1]) / 2)
    ang = math.atan2(uy, ux)  # visual angle equals the plan angle (the y flip is undone by the renderer)
    if ang > math.pi / 2 + 1e-6 or ang <= -math.pi / 2 + 1e-6:  # never upside down
        ang = ang + math.pi if ang <= 0 else ang - math.pi
    dist = (1.2 + it.size * 0.42) * upt
    center = (mid[0] + N[0] * sgn * dist, mid[1] + N[1] * sgn * dist)
    return _DimGeom(lines, center, ang)


# --------------------------------------------------------------------------------------------------------------
# reportlab renderer
# --------------------------------------------------------------------------------------------------------------


def _pdf_style(c: Any, fill: RGBA | None, stroke: RGBA | None, width: float, dash: tuple[float, ...] | None) -> None:
    if fill is not None:
        c.setFillColorRGB(*fill[:3])
        c.setFillAlpha(fill[3])
    if stroke is not None:
        c.setStrokeColorRGB(*stroke[:3])
        c.setStrokeAlpha(stroke[3])
        c.setLineWidth(width)
        c.setDash(list(dash) if dash else [])


def _pdf_text(c: Any, it: Text, vp: Viewport, fonts: tuple[str, str]) -> None:
    from reportlab.pdfbase.pdfmetrics import stringWidth

    text = safe_text(it.text, it.bold)
    if not text.strip():
        return
    font = fonts[1] if it.bold else fonts[0]
    size = it.size
    w = stringWidth(text, font, size)
    if it.fit is not None:
        max_w = it.fit * vp.k
        if w > max_w > 0:
            size = max(it.min_size, size * max_w / w)
            w = stringWidth(text, font, size)
            if it.droppable and w > max_w * 1.15:
                return
    x, y = vp(*it.pos)
    ox, oy = it.offset
    x, y = x + ox, y + oy
    dx = {"middle": -w / 2, "start": 0.0, "end": -w}[it.anchor]
    dy = -size * 0.35
    c.saveState()
    c.translate(x, y)
    if it.angle:
        c.rotate(math.degrees(it.angle))
    if it.halo:
        # Text render mode is PDF graphics state, but reportlab tracks it per text object (a fresh object
        # assumes mode 0 and would not emit "0 Tr"), so the halo is isolated in q/Q and reset explicitly.
        c.saveState()
        c.setStrokeColorRGB(1, 1, 1)
        c.setStrokeAlpha(1)
        c.setLineWidth(max(size * 0.28, 0.6))
        c.setLineJoin(1)
        halo = c.beginText()
        halo.setTextRenderMode(1)  # stroke only
        halo.setFont(font, size)
        halo.setTextOrigin(dx, dy)
        halo.textOut(text)
        halo.setTextRenderMode(0)
        c.drawText(halo)
        c.restoreState()
    c.setFillColorRGB(*it.color[:3])
    c.setFillAlpha(it.color[3])
    c.setFont(font, size)
    c.drawString(dx, dy, text)
    c.restoreState()


def draw_plan_pdf(c: Any, drawing: PlanDrawing, vp: Viewport) -> None:
    """Draw a plan on a reportlab canvas (PDF units: points, y up)."""
    from reportlab.pdfgen.canvas import FILL_EVEN_ODD
    from reportlab.pdfbase.pdfmetrics import stringWidth

    fonts = pdf_font_names()
    c.saveState()
    c.setLineJoin(1)
    c.setLineCap(1)
    for it in drawing.items:
        if isinstance(it, Shape):
            if not it.rings or (it.fill is None and it.stroke is None):
                continue
            p = c.beginPath()
            for ring in it.rings:
                if len(ring) < 2:
                    continue
                pts = [vp(x, y) for x, y in ring]
                p.moveTo(*pts[0])
                for q in pts[1:]:
                    p.lineTo(*q)
                p.close()
            c.saveState()
            _pdf_style(c, it.fill, it.stroke, it.width, it.dash)
            c.drawPath(p, stroke=1 if it.stroke else 0, fill=1 if it.fill else 0, fillMode=FILL_EVEN_ODD)
            c.restoreState()
        elif isinstance(it, Line):
            if len(it.points) < 2:
                continue
            p = c.beginPath()
            pts = [vp(x, y) for x, y in it.points]
            p.moveTo(*pts[0])
            for q in pts[1:]:
                p.lineTo(*q)
            c.saveState()
            _pdf_style(c, None, it.stroke, it.width, it.dash)
            c.drawPath(p, stroke=1, fill=0)
            c.restoreState()
        elif isinstance(it, Arc):
            pts = [vp(x, y) for x, y in _arc_points(it)]
            p = c.beginPath()
            p.moveTo(*pts[0])
            for q in pts[1:]:
                p.lineTo(*q)
            c.saveState()
            _pdf_style(c, None, it.stroke, it.width, it.dash)
            c.drawPath(p, stroke=1, fill=0)
            c.restoreState()
        elif isinstance(it, Text):
            _pdf_text(c, it, vp, fonts)
        elif isinstance(it, Mark):
            x, y = vp(*it.pos)
            c.saveState()
            _pdf_style(c, WHITE, it.color, 0.6, None)
            c.circle(x, y, it.size, stroke=1, fill=1)
            c.line(x - it.size * 1.4, y, x + it.size * 1.4, y)
            c.line(x, y - it.size * 1.4, x, y + it.size * 1.4)
            c.restoreState()
        elif isinstance(it, Dim):
            g = _dim_geometry(it, vp)
            if g is None:
                continue
            c.saveState()
            _pdf_style(c, None, it.color, it.width, None)
            for ln in g.lines:
                c.line(ln[0][0], ln[0][1], ln[1][0], ln[1][1])
            text = safe_text(it.text)
            w = stringWidth(text, fonts[0], it.size)
            c.translate(*g.text_center)
            c.rotate(math.degrees(g.text_angle))
            c.setFillColorRGB(*it.color[:3])
            c.setFont(fonts[0], it.size)
            c.drawString(-w / 2, -it.size * 0.35, text)
            c.restoreState()
    c.restoreState()


def draw_legend_symbol(c: Any, entry: LegendEntry, x: float, y: float, w: float, h: float) -> None:
    """Small swatch for a legend entry in the box (x, y, w, h) on a reportlab canvas."""
    c.saveState()
    c.setLineJoin(1)
    cy = y + h / 2
    if entry.key in ("wall", "partition", "column"):
        fill = {"wall": WALL_FILL, "partition": PARTITION_FILL, "column": COLUMN_FILL}[entry.key]
        _pdf_style(c, fill, BLACK, 0.5, None)
        if entry.key == "column":
            c.rect(x + w / 2 - h / 2, y, h, h, stroke=1, fill=1)
        else:
            c.rect(x, y + h * 0.25, w, h * 0.5, stroke=1, fill=1)
    elif entry.key == "glass":
        _pdf_style(c, GLASS_FILL, GLASS_STROKE, 0.45, None)
        c.rect(x, y + h * 0.3, w, h * 0.4, stroke=1, fill=1)
        c.line(x, cy, x + w, cy)
    elif entry.key == "railing":
        _pdf_style(c, None, RAILING_STROKE, 0.4, (3, 1.5))
        c.line(x, cy, x + w, cy)
    elif entry.key == "door":
        _pdf_style(c, None, DOOR_STROKE, 0.6, None)
        c.line(x + 1, y, x + 1, y + h)
        _pdf_style(c, None, DOOR_STROKE, 0.3, None)
        p = c.beginPath()
        p.arc(x + 1 - h, y - h, x + 1 + h, y + h, startAng=0, extent=90)
        c.drawPath(p, stroke=1, fill=0)
        _pdf_style(c, WALL_FILL, BLACK, 0.4, None)
        c.rect(x + 1 + h, y - 0.8, w - h - 1, 1.6, stroke=1, fill=1)
    elif entry.key == "sliding":
        _pdf_style(c, WHITE, DOOR_STROKE, 0.45, None)
        c.rect(x, cy - 1.6, w * 0.6, 1.4, stroke=1, fill=1)
        c.rect(x + w * 0.4, cy + 0.2, w * 0.6, 1.4, stroke=1, fill=1)
    elif entry.key == "window":
        _pdf_style(c, WHITE, DOOR_STROKE, 0.35, None)
        c.rect(x, y + h * 0.2, w, h * 0.6, stroke=1, fill=1)
        c.line(x, cy, x + w, cy)
    elif entry.key == "opening":
        _pdf_style(c, None, DOOR_STROKE, 0.3, (2, 1.5))
        c.line(x, y + h * 0.25, x + w, y + h * 0.25)
        c.line(x, y + h * 0.75, x + w, y + h * 0.75)
    elif entry.key == "stair":
        _pdf_style(c, STAIR_FILL, OBJECT_STROKE, 0.4, None)
        c.rect(x, y, w, h, stroke=1, fill=1)
        for i in range(1, 5):
            c.line(x + w * i / 5, y, x + w * i / 5, y + h)
    elif entry.key == "object":
        _pdf_style(c, rgba(mix((0.72, 0.65, 0.56), (1, 1, 1), 0.55)), OBJECT_STROKE, 0.4, None)
        c.rect(x + w * 0.15, y, w * 0.7, h, stroke=1, fill=1)
    elif entry.key == "zone":
        col = entry.color or (0.6, 0.6, 0.6)
        _pdf_style(c, rgba(col, 0.25), rgba(col), 0.6, (3, 1.5))
        c.rect(x, y, w, h, stroke=1, fill=1)
    elif entry.key == "key_point":
        _pdf_style(c, WHITE, KEYPOINT_COLOR, 0.6, None)
        c.circle(x + w / 2, cy, 2.2, stroke=1, fill=1)
        c.line(x + w / 2 - 3.2, cy, x + w / 2 + 3.2, cy)
        c.line(x + w / 2, cy - 3.2, x + w / 2, cy + 3.2)
    elif entry.key == "exit":
        fonts = pdf_font_names()
        c.setFillColorRGB(*EXIT_COLOR[:3])
        c.setFont(fonts[1], 5.5)
        c.drawCentredString(x + w / 2, cy - 2, "EXIT")
    c.restoreState()


# --------------------------------------------------------------------------------------------------------------
# Pillow renderer
# --------------------------------------------------------------------------------------------------------------


def _px_color(c: RGBA) -> tuple[int, int, int]:
    """Opaque colour; partial alpha strokes are blended over white (thumbnails only)."""
    a = c[3]
    return tuple(int(round(255 * (ch * a + (1 - a)))) for ch in c[:3])  # type: ignore[return-value]


def _dash_segments(pts: list[Pt], dash: tuple[float, ...]) -> list[list[Pt]]:
    out: list[list[Pt]] = []
    pattern = [max(d, 0.5) for d in dash] or [1.0]
    idx, remaining, on = 0, pattern[0], True
    current: list[Pt] = [pts[0]]
    for a, b in zip(pts, pts[1:]):
        seg_len = math.dist(a, b)
        pos = 0.0
        while seg_len - pos > 1e-9:
            step = min(remaining, seg_len - pos)
            t = (pos + step) / seg_len
            p = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
            if on:
                current.append(p)
            pos += step
            remaining -= step
            if remaining <= 1e-9:
                if on and len(current) > 1:
                    out.append(current)
                on = not on
                idx = (idx + 1) % len(pattern)
                remaining = pattern[idx]
                current = [p]
    if on and len(current) > 1:
        out.append(current)
    return out


class _PilRenderer:
    def __init__(self, img: Image.Image, vp: Viewport, ppt: float) -> None:
        self.img = img
        self.draw = ImageDraw.Draw(img)
        self.vp = vp
        self.ppt = ppt  # pixels per point

    def width(self, pt: float) -> int:
        return max(1, int(round(pt * self.ppt)))

    def polyline(self, pts: list[Pt], color: RGBA, width_pt: float, dash: tuple[float, ...] | None,
                 closed: bool = False) -> None:
        if len(pts) < 2:
            return
        if closed:
            pts = pts + [pts[0]]
        col = _px_color(color)
        w = self.width(width_pt)
        segments = _dash_segments(pts, tuple(d * self.ppt for d in dash)) if dash else [pts]
        for seg in segments:
            self.draw.line(seg, fill=col, width=w, joint="curve")

    def fill(self, rings: list[list[Pt]], color: RGBA) -> None:
        ext = rings[0]
        if len(ext) < 3:
            return
        xs = [p[0] for p in ext]
        ys = [p[1] for p in ext]
        x0, y0 = max(int(math.floor(min(xs))) - 1, 0), max(int(math.floor(min(ys))) - 1, 0)
        x1 = min(int(math.ceil(max(xs))) + 2, self.img.width)
        y1 = min(int(math.ceil(max(ys))) + 2, self.img.height)
        if x1 <= x0 or y1 <= y0:
            return
        mask = Image.new("L", (x1 - x0, y1 - y0), 0)
        md = ImageDraw.Draw(mask)
        md.polygon([(x - x0, y - y0) for x, y in ext], fill=255)
        for hole in rings[1:]:
            if len(hole) >= 3:
                md.polygon([(x - x0, y - y0) for x, y in hole], fill=0)
        alpha = max(0.0, min(1.0, color[3]))
        if alpha < 0.999:
            lut = [int(v * alpha) for v in range(256)]
            mask = mask.point(lut)
        self.img.paste(tuple(int(round(255 * ch)) for ch in color[:3]), (x0, y0, x1, y1), mask)

    def text(self, it: Text) -> None:
        text = safe_text(it.text, it.bold)
        if not text.strip():
            return
        size_px = it.size * self.ppt
        font = pil_font(int(round(size_px)), it.bold)
        w = font.getlength(text)
        if it.fit is not None:
            max_w = it.fit * self.vp.k
            if w > max_w > 0:
                size_px = max(it.min_size * self.ppt, size_px * max_w / w)
                font = pil_font(int(round(size_px)), it.bold)
                w = font.getlength(text)
                if it.droppable and w > max_w * 1.15:
                    return
        if size_px < 7:  # unreadable in a thumbnail
            return
        x, y = self.vp(*it.pos)
        ox, oy = it.offset
        x, y = x + ox * self.ppt, y - oy * self.ppt
        anchor = {"middle": "mm", "start": "lm", "end": "rm"}[it.anchor]
        stroke = max(1, int(round(size_px * 0.14))) if it.halo else 0
        if abs(it.angle) < 1e-6:
            self.draw.text((x, y), text, font=font, fill=_px_color(it.color), anchor=anchor, stroke_width=stroke,
                           stroke_fill=(255, 255, 255))
            return
        pad = int(size_px) + stroke * 2 + 4
        tmp = Image.new("RGBA", (int(w) + 2 * pad, int(size_px * 1.6) + 2 * pad), (255, 255, 255, 0))
        ImageDraw.Draw(tmp).text((tmp.width / 2, tmp.height / 2), text, font=font, fill=(*_px_color(it.color), 255),
                                 anchor="mm", stroke_width=stroke, stroke_fill=(255, 255, 255, 255))
        rot = tmp.rotate(math.degrees(it.angle), expand=True, resample=Image.BICUBIC)
        self.img.paste(rot, (int(x - rot.width / 2), int(y - rot.height / 2)), rot)

    def render(self, drawing: PlanDrawing) -> None:
        vp = self.vp
        for it in drawing.items:
            if isinstance(it, Shape):
                rings = [[vp(x, y) for x, y in r] for r in it.rings if len(r) >= 2]
                if not rings:
                    continue
                if it.fill is not None and it.fill[3] > 0:
                    self.fill(rings, it.fill)
                if it.stroke is not None:
                    for r in rings:
                        self.polyline(r, it.stroke, it.width, it.dash, closed=True)
            elif isinstance(it, Line):
                self.polyline([vp(x, y) for x, y in it.points], it.stroke, it.width, it.dash)
            elif isinstance(it, Arc):
                self.polyline([vp(x, y) for x, y in _arc_points(it)], it.stroke, it.width, it.dash)
            elif isinstance(it, Text):
                self.text(it)
            elif isinstance(it, Mark):
                x, y = vp(*it.pos)
                r = it.size * self.ppt
                col = _px_color(it.color)
                self.draw.ellipse((x - r, y - r, x + r, y + r), fill=(255, 255, 255), outline=col,
                                  width=self.width(0.6))
                self.draw.line([(x - r * 1.4, y), (x + r * 1.4, y)], fill=col, width=self.width(0.6))
                self.draw.line([(x, y - r * 1.4), (x, y + r * 1.4)], fill=col, width=self.width(0.6))
            elif isinstance(it, Dim):
                g = _dim_geometry(it, vp, upt=self.ppt)
                if g is None:
                    continue
                for ln in g.lines:
                    self.polyline(ln, it.color, it.width, None)
                self.text(Text(self._unmap(g.text_center), it.text, size=it.size, color=it.color,
                               angle=g.text_angle, halo=False))

    def _unmap(self, p: Pt) -> Pt:
        """Paper (pixel) position → plan metres (inverse of the viewport)."""
        vp = self.vp
        return ((p[0] - vp.px) / vp.k + vp.cx, -(p[1] - vp.py) / vp.k + vp.cy)


def render_plan_png(layout: Layout, width_px: int = 1600, highlight_ids: Iterable[str] | None = None, *,
                    level_id: str | None = None, show_labels: bool = True, show_zones: bool = True,
                    background: str = "#ffffff") -> bytes:
    """Render a plan thumbnail (PNG bytes) of one level, ``width_px`` wide; height follows the aspect ratio."""
    width_px = int(max(64, min(width_px, 8000)))
    drawing = build_plan(layout, level_id=level_id, show_zones=show_zones, show_labels=show_labels,
                         highlight_ids=highlight_ids)
    ss = 2
    ppt = width_px / 800.0
    margin = max(8.0, width_px * 0.03)
    k = (width_px - 2 * margin) / max(drawing.width_m, 1e-6)
    height_px = int(min(max(drawing.height_m * k + 2 * margin, 64), width_px * 4))
    if drawing.height_m * k + 2 * margin > height_px:  # very tall plans: fit the height instead
        k = (height_px - 2 * margin) / max(drawing.height_m, 1e-6)
    W, H = width_px * ss, height_px * ss
    img = Image.new("RGB", (W, H), parse_color_255(background))
    bx0, by0, bx1, by1 = drawing.bounds
    vp = Viewport(k * ss, (bx0 + bx1) / 2, (by0 + by1) / 2, W / 2, H / 2, flip_y=True)
    _PilRenderer(img, vp, ppt * ss).render(drawing)
    img = img.resize((width_px, height_px), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


def parse_color_255(value: str) -> tuple[int, int, int]:
    rgb = parse_color(value, "#ffffff")
    return (int(round(rgb[0] * 255)), int(round(rgb[1] * 255)), int(round(rgb[2] * 255)))
