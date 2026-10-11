"""Constraint checks per space type (DT-FR-34): collisions, aisles, door/exit clearance, wheelchair route,
exit distance and capacity. Every violation carries the measured and required values plus a location so
the editor can pin it in place."""
from __future__ import annotations

import hashlib
import math
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field
from shapely.geometry import LineString
from shapely.ops import nearest_points
from shapely.strtree import STRtree

from ..library.catalog import category_props
from ..schemas.layout import LayoutObject
from .context import PERSON_RADIUS, EvalContext, fmt_m
from .shapes import HEADROOM, blocks_walking, opening_clearance_polygons, z_overlap

MAX_PER_RULE = 300
TUCK_HOSTS = {"table", "desk", "counter", "booth", "checkout"}
TUCK_GUESTS = {"chair", "stool"}

Rule = Literal[
    "collision", "wall_collision", "outside_floor", "aisle", "wall_gap", "door_clearance", "exit_clearance",
    "wheelchair_route", "accessible_share", "no_entrance", "no_exit", "trapped", "exit_distance", "capacity",
    "occupant_load", "two_exits", "floor_outline",
]


class Violation(BaseModel):
    id: str
    rule: Rule
    severity: Literal["error", "warning", "info"]
    message: str
    element_ids: list[str] = Field(default_factory=list)
    location: tuple[float, float] | None = None
    measured: float | None = None
    required: float | None = None
    geometry: list[list[tuple[float, float]]] | None = None
    level: str | None = None


def _vid(rule: str, *ids: str) -> str:
    return rule + ":" + hashlib.sha1("|".join(sorted(ids)).encode()).hexdigest()[:10]


def _name(o: LayoutObject) -> str:
    return o.label or o.category.replace("_", " ")


def _coords(g) -> list[tuple[float, float]]:
    if hasattr(g, "exterior"):
        return [(round(x, 3), round(y, 3)) for x, y in g.exterior.coords]
    return [(round(x, 3), round(y, 3)) for x, y in g.coords]


class _Collector:
    def __init__(self, level: str) -> None:
        self.items: list[Violation] = []
        self.counts: dict[str, int] = {}
        self.level = level

    def add(self, v: Violation) -> None:
        n = self.counts.get(v.rule, 0)
        self.counts[v.rule] = n + 1
        if n < MAX_PER_RULE:
            v.level = self.level
            self.items.append(v)


def _enabled(ctx: EvalContext, rule: str) -> bool:
    return ctx.lay.constraints.enabled.get(rule, True)


def check_collisions(ctx: EvalContext, out: _Collector) -> None:
    objs = ctx.solid_objects
    if not objs:
        return
    fps = [ctx.footprint(o) for o in objs]
    pairs = ctx.solid_tree.query(fps, predicate="intersects")
    for i, j in zip(*pairs):
        if i >= j:
            continue
        a, b = objs[i], objs[j]
        if not z_overlap(a, b):
            continue
        inter = fps[i].intersection(fps[j])
        if inter.area <= 1e-4:
            continue
        guest, host = (a, b) if a.category in TUCK_GUESTS else (b, a)
        if guest.category in TUCK_GUESTS and host.category in TUCK_HOSTS:
            g_fp = fps[i] if guest is a else fps[j]
            if inter.area / max(g_fp.area, 1e-6) <= 0.6:
                continue  # chair tucked under a table / stool under a counter
        c = inter.centroid
        out.add(Violation(
            id=_vid("collision", a.id, b.id), rule="collision", severity="error",
            message=f"{_name(a).capitalize()} overlaps {_name(b)} by {inter.area:.2f} m²",
            element_ids=[a.id, b.id], location=(c.x, c.y), measured=inter.area, required=0.0,
            geometry=[_coords(inter.convex_hull)] if inter.area > 0 else None,
        ))
    # columns
    for cid, cpoly in ctx.geo.columns.items():
        for k in ctx.solid_tree.query(cpoly, predicate="intersects"):
            o = objs[k]
            inter = fps[k].intersection(cpoly)
            if inter.area > 1e-4:
                c = inter.centroid
                out.add(Violation(id=_vid("collision", o.id, cid), rule="collision", severity="error",
                                  message=f"{_name(o).capitalize()} overlaps a column", element_ids=[o.id, cid],
                                  location=(c.x, c.y), measured=inter.area, required=0.0))


def check_walls_and_floor(ctx: EvalContext, out: _Collector) -> None:
    geo = ctx.geo
    walls = list(geo.walls.items())
    wall_tree = STRtree([g for _, g in walls]) if walls else None
    solid = geo.walls_solid
    floor_buf = geo.floor.buffer(0.02) if geo.floor_known else None
    for o in ctx.solid_objects:
        fp = ctx.footprint(o)
        if o.elevation < HEADROOM and wall_tree is not None and not solid.is_empty:
            shrunk = fp.buffer(-0.01)
            if not shrunk.is_empty and shrunk.intersects(solid):
                inter = shrunk.intersection(solid)
                hit_ids = [walls[k][0] for k in wall_tree.query(shrunk, predicate="intersects")]
                c = inter.centroid if not inter.is_empty else fp.centroid
                out.add(Violation(
                    id=_vid("wall_collision", o.id), rule="wall_collision", severity="error",
                    message=f"{_name(o).capitalize()} cuts into a wall", element_ids=[o.id, *hit_ids],
                    location=(c.x, c.y), measured=inter.area,
                ))
        if floor_buf is not None:
            outside = fp.difference(floor_buf)
            if outside.area > 0.01:
                c = outside.centroid
                out.add(Violation(
                    id=_vid("outside_floor", o.id), rule="outside_floor", severity="error",
                    message=f"{_name(o).capitalize()} is {outside.area:.2f} m² outside the floor outline",
                    element_ids=[o.id], location=(c.x, c.y), measured=outside.area,
                ))


def _gap_filled(ctx: EvalContext, p, q, skip: tuple[str, ...]) -> bool:
    seg = LineString([(p.x, p.y), (q.x, q.y)])
    if seg.length < 1e-6:
        return False
    for k in ctx.solid_tree.query(seg, predicate="intersects"):
        o = ctx.solid_objects[k]
        if o.id in skip or not blocks_walking(o):
            continue
        if ctx.footprint(o).intersection(seg).length > 0.5 * seg.length:
            return True
    return False


def check_aisles(ctx: EvalContext, out: _Collector) -> None:
    cfg = ctx.lay.constraints
    min_aisle, tol = cfg.min_aisle, cfg.touch_tolerance
    if min_aisle <= 0:
        return
    objs = [o for o in ctx.solid_objects if category_props(o.category).aisle_check and blocks_walking(o)]
    if len(objs) >= 2:
        fps = [ctx.footprint(o) for o in objs]
        tree = STRtree(fps)
        pairs = tree.query([f.buffer(min_aisle, quad_segs=4) for f in fps], predicate="intersects")
        for i, j in zip(*pairs):
            if i >= j:
                continue
            d = fps[i].distance(fps[j])
            if tol < d < min_aisle - 1e-3:
                p, q = nearest_points(fps[i], fps[j])
                if _gap_filled(ctx, p, q, (objs[i].id, objs[j].id)):
                    continue  # another object sits in the gap (e.g. a run of shelves): not an aisle
                a, b = objs[i], objs[j]
                out.add(Violation(
                    id=_vid("aisle", a.id, b.id), rule="aisle", severity="error",
                    message=f"Aisle between {_name(a)} and {_name(b)} is {fmt_m(d)} (min {fmt_m(min_aisle)})",
                    element_ids=[a.id, b.id], location=((p.x + q.x) / 2, (p.y + q.y) / 2), measured=d,
                    required=min_aisle, geometry=[[(p.x, p.y), (q.x, q.y)]],
                ))
    # narrow gaps between objects and walls/columns: someone may try to pass, so warn
    solid = ctx.geo.walls_solid
    others = list(ctx.geo.columns.items())
    if not solid.is_empty:
        others.append(("walls", solid))
    if not others:
        return
    for o in objs:
        fp = ctx.footprint(o)
        for gid, g in others:
            d = fp.distance(g)
            if max(0.45, tol) < d < min_aisle - 1e-3:
                p, q = nearest_points(fp, g)
                out.add(Violation(
                    id=_vid("wall_gap", o.id, gid), rule="wall_gap", severity="warning",
                    message=f"Gap between {_name(o)} and the wall/column is {fmt_m(d)} (min {fmt_m(min_aisle)})",
                    element_ids=[o.id], location=((p.x + q.x) / 2, (p.y + q.y) / 2), measured=d,
                    required=min_aisle, geometry=[[(p.x, p.y), (q.x, q.y)]],
                ))


def check_openings(ctx: EvalContext, out: _Collector) -> None:
    cfg = ctx.lay.constraints
    wmap = ctx.lay.wall_map()
    objs = ctx.solid_objects
    for op in ctx.lay.openings:
        if op.kind == "window":
            continue
        rule = "exit_clearance" if op.is_exit else "door_clearance"
        if not _enabled(ctx, rule):
            continue
        depth = cfg.exit_clearance if op.is_exit else cfg.door_clearance
        for rect in opening_clearance_polygons(op, wmap[op.wall_id], depth):
            for k in ctx.solid_tree.query(rect, predicate="intersects"):
                o = objs[k]
                if o.elevation >= HEADROOM:
                    continue
                inter = rect.intersection(ctx.footprint(o))
                if inter.area > 0.005:
                    c = inter.centroid
                    kind = "Fire exit" if op.is_exit else "Door"
                    out.add(Violation(
                        id=_vid(rule, op.id, o.id), rule=rule, severity="error",
                        message=f"{kind} clearance ({fmt_m(depth)}) blocked by {_name(o)}",
                        element_ids=[op.id, o.id], location=(c.x, c.y), measured=inter.area, required=depth,
                        geometry=[_coords(rect)],
                    ))


def _seating_targets(ctx: EvalContext) -> list[LayoutObject]:
    return [o for o in ctx.objects if category_props(o.category).seating and (o.seats > 0 or o.category in TUCK_HOSTS)]


def check_wheelchair(ctx: EvalContext, out: _Collector, report: dict) -> None:
    cfg = ctx.lay.constraints
    r = cfg.wheelchair_width / 2
    if not ctx.entrance_points:
        if ctx.lay.walls or ctx.lay.objects:
            out.add(Violation(id=_vid("no_entrance", "layout"), rule="no_entrance", severity="warning",
                              message="No entrance marked: mark a door as entrance to check wheelchair and walking routes"))
        return
    field_ = ctx.entrance_field(r)
    if not np.isfinite(field_).any():
        out.add(Violation(id=_vid("wheelchair_route", "entrance"), rule="wheelchair_route", severity="error",
                          message=f"No entrance admits a {cfg.wheelchair_width:.2f} m wheelchair route (door too narrow or blocked)",
                          element_ids=[i for i, _ in ctx.entrance_points],
                          location=ctx.entrance_points[0][1], required=cfg.wheelchair_width))
        report.update(reachable_share=0.0, unreachable=[o.id for o in _seating_targets(ctx)])
        return
    targets = _seating_targets(ctx)
    total = reach = 0.0
    unreachable: list[str] = []
    for o in targets:
        weight = float(o.seats or 1)
        total += weight
        d = ctx.distance_to(field_, ctx.footprint(o), r)
        if math.isfinite(d):
            reach += weight
        else:
            unreachable.append(o.id)
    share = reach / total if total else 1.0
    report.update(reachable_share=share, unreachable=unreachable)
    if total and share < cfg.min_accessible_share:
        out.add(Violation(
            id=_vid("accessible_share", "layout"), rule="accessible_share", severity="error",
            message=f"Only {share:.0%} of seating is reachable by wheelchair (min {cfg.min_accessible_share:.0%})",
            element_ids=unreachable[:50], measured=share, required=cfg.min_accessible_share,
        ))
    for o in ctx.objects:
        if category_props(o.category).service_point:
            d = ctx.distance_to(field_, ctx.footprint(o), r)
            if not math.isfinite(d):
                c = ctx.footprint(o).centroid
                out.add(Violation(
                    id=_vid("wheelchair_route", o.id), rule="wheelchair_route", severity="error",
                    message=f"{_name(o).capitalize()} cannot be reached with a {cfg.wheelchair_width:.2f} m wheelchair route",
                    element_ids=[o.id], location=(c.x, c.y), required=cfg.wheelchair_width,
                ))


def check_egress(ctx: EvalContext, out: _Collector, report: dict) -> None:
    cfg = ctx.lay.constraints
    if not ctx.exit_list:
        if ctx.lay.walls:
            out.add(Violation(id=_vid("no_exit", "layout"), rule="no_exit", severity="error",
                              message="No door or exit in the layout"))
        return
    field_ = ctx.exit_field(PERSON_RADIUS)
    worst = 0.0
    dists = []
    for o in ctx.objects:
        props = category_props(o.category)
        if not (props.seating or props.service_point) or props.overlay:
            continue
        fp = ctx.footprint(o)
        d = ctx.distance_to(field_, fp, PERSON_RADIUS)
        c = fp.centroid
        if not math.isfinite(d):
            out.add(Violation(id=_vid("trapped", o.id), rule="trapped", severity="error",
                              message=f"No walking route from {_name(o)} to any exit", element_ids=[o.id],
                              location=(c.x, c.y)))
            continue
        dists.append(d)
        worst = max(worst, d)
        if cfg.max_exit_distance and d > cfg.max_exit_distance:
            out.add(Violation(
                id=_vid("exit_distance", o.id), rule="exit_distance", severity="error",
                message=f"{_name(o).capitalize()} is {fmt_m(d)} from the nearest exit (max {fmt_m(cfg.max_exit_distance)})",
                element_ids=[o.id], location=(c.x, c.y), measured=d, required=cfg.max_exit_distance,
            ))
    report.update(max_exit_distance=worst if dists else None,
                  mean_exit_distance=(sum(dists) / len(dists)) if dists else None)


def check_capacity(ctx: EvalContext, out: _Collector, capacity_total: int, floor_area: float) -> None:
    cfg = ctx.lay.constraints
    if cfg.max_capacity and capacity_total > cfg.max_capacity:
        out.add(Violation(id=_vid("capacity", "layout"), rule="capacity", severity="error",
                          message=f"Capacity {capacity_total} exceeds the maximum of {cfg.max_capacity}",
                          measured=capacity_total, required=cfg.max_capacity))
    if cfg.occupant_load_m2 and cfg.enforce_occupant_load and floor_area > 0:
        limit = int(floor_area / cfg.occupant_load_m2)
        if capacity_total > limit:
            out.add(Violation(id=_vid("occupant_load", "layout"), rule="occupant_load", severity="error",
                              message=f"Capacity {capacity_total} exceeds the occupant load limit of {limit} "
                                      f"({cfg.occupant_load_m2} m² per person)",
                              measured=capacity_total, required=limit))
    n_exits = len(ctx.exit_list)
    if capacity_total > 49 and n_exits < 2 and ctx.lay.openings:
        out.add(Violation(id=_vid("two_exits", "layout"), rule="two_exits", severity="warning",
                          message=f"{capacity_total} occupants usually require at least two exits (found {n_exits})",
                          measured=n_exits, required=2))


def run_checks(ctx: EvalContext, capacity_total: int, floor_area: float) -> tuple[list[Violation], dict, dict]:
    out = _Collector(ctx.level_id)
    report: dict = {}
    cfg = ctx.lay.constraints
    if "floor_outline_missing" in ctx.geo.warnings and (ctx.lay.objects or ctx.lay.walls):
        out.add(Violation(id=_vid("floor_outline", "layout"), rule="floor_outline", severity="info",
                          message="No closed floor outline: draw closed walls or a room so outside-floor checks can run"))
    if cfg.check_collisions and _enabled(ctx, "collision"):
        check_collisions(ctx, out)
    if _enabled(ctx, "wall_collision"):
        check_walls_and_floor(ctx, out)
    if _enabled(ctx, "aisle"):
        check_aisles(ctx, out)
    check_openings(ctx, out)
    if _enabled(ctx, "wheelchair_route"):
        check_wheelchair(ctx, out, report)
    if _enabled(ctx, "exit_distance"):
        check_egress(ctx, out, report)
    if _enabled(ctx, "capacity"):
        check_capacity(ctx, out, capacity_total, floor_area)
    return out.items, out.counts, report

