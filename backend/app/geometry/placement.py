"""Automatic placement of N library items in free floor space.

Used by natural-language editing ("add 12 round tables for 10 facing the stage with 1.5 m aisles") and by the
layout optimiser. Sizes always come from the library; the gap is the clear aisle between footprints.
Convention: an object "faces" the direction of its local +y axis.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import shapely
from shapely import affinity
from shapely.geometry import Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from ..library.catalog import LibraryItem, category_props
from ..schemas.layout import Layout, LayoutObject, new_id
from .shapes import as_polygonal, object_footprint, opening_clearance_polygons, plan_geometry, polygon_from_coords


@dataclass
class PlacementResult:
    objects: list[LayoutObject]
    requested: int | None
    placed: int
    capacity_left: int
    notes: list[str] = field(default_factory=list)


def facing_rotation(pos: tuple[float, float], target: tuple[float, float]) -> float:
    """Rotation that makes local +y point from ``pos`` towards ``target``."""
    return math.atan2(target[1] - pos[1], target[0] - pos[0]) - math.pi / 2


def free_region(layout: Layout, gap: float, region: BaseGeometry | None = None, wall_margin: float | None = None,
                exclude_ids: set[str] | None = None, level_id: str | None = None) -> BaseGeometry:
    """Floor area where a new footprint may go while keeping ``gap`` to existing objects and clear doors."""
    geo = plan_geometry(layout, level_id)
    lay = geo.layout
    area = geo.floor if region is None else as_polygonal(region.intersection(geo.floor) if geo.floor_known else region)
    # 0.3 m keeps items off the wall without leaving a 'narrow gap' someone might try to squeeze through
    wm = 0.3 if wall_margin is None else wall_margin
    cuts: list[BaseGeometry] = []
    if not geo.walls_solid.is_empty:
        cuts.append(geo.walls_solid.buffer(wm, join_style="mitre"))
    exclude_ids = exclude_ids or set()
    for o in lay.objects:
        if o.id in exclude_ids or category_props(o.category).overlay:
            continue
        cuts.append(geo.footprints[o.id].buffer(gap, quad_segs=4))
    cuts += [c.buffer(gap, quad_segs=4) for c in geo.columns.values()]
    cuts += [polygon_from_coords(z.polygon) for z in lay.zones if z.kind in ("no_go", "queue", "stage", "dance_floor",
                                                                              "kitchen")]
    wmap = lay.wall_map()
    cfg = lay.constraints
    for op in lay.openings:
        if op.kind == "window":
            continue
        depth = cfg.exit_clearance if op.is_exit else cfg.door_clearance
        cuts += opening_clearance_polygons(op, wmap[op.wall_id], max(depth, 0.8))
    if cuts:
        area = area.difference(unary_union(cuts))
    return as_polygonal(area)


def _footprint(w: float, d: float, shape: str, x: float, y: float, rot: float) -> Polygon:
    if shape == "round":
        poly = affinity.scale(Point(0, 0).buffer(1.0, quad_segs=8), w / 2, d / 2)
    else:
        poly = box(-w / 2, -d / 2, w / 2, d / 2)
    if rot:
        poly = affinity.rotate(poly, rot, origin=(0, 0), use_radians=True)
    return affinity.translate(poly, x, y)


def grid_candidates(area: BaseGeometry, w: float, d: float, gap: float, theta: float, shape: str = "box",
                    phases: int = 4) -> list[tuple[float, float]]:
    """Centres of a lattice (pitch = size + gap) rotated by ``theta`` whose footprints fit in ``area``.
    Several lattice phases are tried and the one fitting most items wins."""
    if area.is_empty:
        return []
    c = area.centroid
    local = affinity.rotate(area, -theta, origin=c, use_radians=True)
    minx, miny, maxx, maxy = local.bounds
    px, py = w + gap, d + gap
    if px <= 0 or py <= 0:
        return []
    shapely.prepare(area)
    best: list[tuple[float, float]] = []
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    for i in range(phases):
        for j in range(phases):
            xs = np.arange(minx + w / 2 + px * i / phases, maxx - w / 2 + 1e-9, px)
            ys = np.arange(miny + d / 2 + py * j / phases, maxy - d / 2 + 1e-9, py)
            if xs.size == 0 or ys.size == 0:
                continue
            gx, gy = np.meshgrid(xs, ys)
            lx, ly = gx.ravel() - c.x, gy.ravel() - c.y
            wx = c.x + lx * cos_t - ly * sin_t
            wy = c.y + lx * sin_t + ly * cos_t
            if wx.size > 20000:
                continue
            fps = [_footprint(w, d, shape, x, y, theta) for x, y in zip(wx, wy)]
            ok = shapely.contains(area, fps)
            pts = [(float(x), float(y)) for x, y, k in zip(wx, wy, ok) if k]
            if len(pts) > len(best):
                best = pts
    return best


def arc_candidates(area: BaseGeometry, w: float, d: float, gap: float, target: tuple[float, float],
                   shape: str = "box", max_rows: int = 60) -> list[tuple[float, float, float]]:
    """Rows on concentric arcs around ``target`` (theatre / ceremony seating). Returns (x, y, rotation)."""
    if area.is_empty:
        return []
    tx, ty = target
    shapely.prepare(area)
    r0 = max(area.distance(Point(target)) + d / 2, d)
    rep = area.representative_point()
    phi0 = math.atan2(rep.y - ty, rep.x - tx)
    out: list[tuple[float, float, float]] = []
    for k in range(max_rows):
        r = r0 + k * (d + gap)
        step = 2 * math.asin(min(1.0, (w + gap) / (2 * r)))
        if step <= 0:
            break
        n_side = int(math.pi / 2 / step)
        row = []
        for s in range(-n_side, n_side + 1):
            a = phi0 + s * step
            x, y = tx + r * math.cos(a), ty + r * math.sin(a)
            rot = facing_rotation((x, y), target)
            if area.contains(_footprint(w, d, shape, x, y, rot)):
                row.append((x, y, rot))
        if not row and k > 3 and not out:
            continue
        out.extend(row)
        if r > 200:
            break
    return out


def place_items(layout: Layout, item: LibraryItem, count: int | None, gap: float, *,
                region: BaseGeometry | None = None, facing: tuple[float, float] | None = None,
                arrangement: Literal["grid", "arc", "auto"] = "auto", rotation: float | None = None,
                level_id: str | None = None, label_prefix: str | None = None) -> PlacementResult:
    w, d, h = item.size
    area = free_region(layout, gap, region, level_id=level_id)
    notes: list[str] = []
    if area.is_empty:
        return PlacementResult([], count, 0, 0, ["no free floor area is left for these items"])
    if arrangement == "arc" and facing is None:
        notes.append("arc arrangement needs a target to face; using a grid")
        arrangement = "grid"
    if arrangement == "auto":
        arrangement = "arc" if (facing is not None and item.category in ("chair",) and item.seats >= 1) else "grid"

    placed: list[tuple[float, float, float]] = []
    if arrangement == "arc":
        placed = arc_candidates(area, w, d, gap, facing, item.shape)  # type: ignore[arg-type]
        if facing is not None:
            placed.sort(key=lambda p: math.dist(p[:2], facing))
    else:
        if rotation is not None:
            theta = rotation
        elif facing is not None:
            c = area.centroid
            theta = facing_rotation((c.x, c.y), facing)
            # keep rows square to the room when the target is roughly axis-aligned
            snapped = round(theta / (math.pi / 2)) * (math.pi / 2)
            if abs(theta - snapped) < math.radians(12):
                theta = snapped
        else:
            rect = shapely.minimum_rotated_rectangle(area)
            xs = list(rect.exterior.coords)
            theta = math.atan2(xs[1][1] - xs[0][1], xs[1][0] - xs[0][0])
            theta = theta % (math.pi / 2)
            if theta > math.pi / 4:
                theta -= math.pi / 2
        pts = grid_candidates(area, w, d, gap, theta, item.shape)
        if facing is not None:
            pts.sort(key=lambda p: math.dist(p, facing))
        else:
            c = area.centroid
            pts.sort(key=lambda p: (round(math.dist(p, (c.x, c.y)), 1), p[1], p[0]))
        placed = [(x, y, theta) for x, y in pts]

    capacity = len(placed)
    n = capacity if count is None else min(count, capacity)
    if count is not None and capacity < count:
        notes.append(f"only {capacity} of {count} fit with {gap:.2f} m aisles")
    # keep the chosen subset in reading order (front rows first) for stable labels
    chosen = placed[:n]
    objs = []
    for i, (x, y, rot) in enumerate(chosen):
        objs.append(LayoutObject(
            id=new_id("obj"), level=level_id or layout.levels[0].id, library_id=item.id, category=item.category,
            label=f"{label_prefix} {i + 1}" if label_prefix else None, position=(round(x, 3), round(y, 3)),
            rotation=rot, size=item.size, shape=item.shape, seats=item.seats, source="generated",
            material={"color": item.color},
        ))
    return PlacementResult(objs, count, len(objs), capacity - len(objs), notes)


def remaining_capacity(layout: Layout, item: LibraryItem, gap: float, region: BaseGeometry | None = None) -> int:
    return place_items(layout, item, None, gap, region=region).placed


def footprint_of(o: LayoutObject) -> Polygon:
    return object_footprint(o)
