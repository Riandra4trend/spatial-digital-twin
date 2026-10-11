"""Per-option metrics (DT-FR-42/43): capacity, free floor area, walking distances between key points,
sightlines to stages/screens and an egress estimate."""
from __future__ import annotations

import math
from collections import Counter
from typing import Any

import numpy as np
from shapely.geometry import LineString, Point
from shapely.ops import unary_union
from shapely.strtree import STRtree

from ..library.catalog import category_props
from ..schemas.layout import Layout, RouteEnd, RouteSpec
from .context import PERSON_RADIUS, EvalContext
from .shapes import as_polygonal, polygon_from_coords, seat_positions

WALK_SPEED = 1.2           # m/s, egress walking speed
DOOR_FLOW = 1.3            # persons per metre of clear width per second (SFPE specific flow)
SEATED_EYE = 1.2
STANDING_EYE = 1.6


def capacity(lay: Layout, ctx: EvalContext | None = None) -> dict[str, int]:
    seats = sum(o.seats for o in lay.objects)
    standing = 0
    for z in lay.zones:
        if z.standing_density:
            poly = polygon_from_coords(z.polygon)
            if ctx is not None:
                poly = poly.difference(ctx.geo.obstacles)
            standing += int(poly.area * z.standing_density)
    return {"seats": seats, "standing": standing, "total": seats + standing}


def default_routes(lay: Layout) -> list[RouteSpec]:
    t = lay.space_type
    kp_kinds = {k.kind for k in lay.key_points}
    cats = {o.category for o in lay.objects}

    def r(name: str, s: tuple[str, str], g: tuple[str, str]) -> RouteSpec:
        return RouteSpec(id=f"auto:{name}", name=name, source=RouteEnd(kind=s[0], ref=s[1]),  # type: ignore[arg-type]
                         target=RouteEnd(kind=g[0], ref=g[1]))  # type: ignore[arg-type]

    out: list[RouteSpec] = []
    entrance = ("key_point", "kind:entrance")
    if t in ("cafe", "restaurant"):
        out.append(r("Entrance → counter", entrance, ("category", "counter")))
        if "table" in cats:
            out.append(r("Counter → tables", ("category", "counter"), ("category", "table")))
        if "kitchen" in kp_kinds and "table" in cats:
            out.append(r("Kitchen → tables", ("key_point", "kind:kitchen"), ("category", "table")))
    elif t == "retail":
        out.append(r("Entrance → checkout", entrance, ("category", "checkout")))
        if "shelf" in cats:
            out.append(r("Entrance → shelves", entrance, ("category", "shelf")))
    elif t == "event":
        if "stage" in cats:
            out.append(r("Entrance → stage", entrance, ("category", "stage")))
        if "table" in cats:
            out.append(r("Entrance → tables", entrance, ("category", "table")))
        if "kitchen" in kp_kinds and "table" in cats:
            out.append(r("Kitchen → tables", ("key_point", "kind:kitchen"), ("category", "table")))
    elif t == "warehouse":
        src = ("key_point", "kind:packing") if "packing" in kp_kinds else ("category", "counter")
        for cat in ("rack", "shelf"):
            if cat in cats:
                out.append(r(f"Packing → {cat}s", src, ("category", cat)))
    elif t == "office":
        if "desk" in cats:
            out.append(r("Entrance → desks", entrance, ("category", "desk")))
    else:
        if any(category_props(c).service_point for c in cats):
            out.append(r("Entrance → service point", entrance, ("category", "counter")))
    return out


def route_metrics(ctx: EvalContext, routes: list[RouteSpec]) -> list[dict[str, Any]]:
    res: list[dict[str, Any]] = []
    for rt in routes:
        sources = ctx.resolve(rt.source.kind, rt.source.ref)
        targets = ctx.resolve(rt.target.kind, rt.target.ref)
        item: dict[str, Any] = {"id": rt.id, "name": rt.name, "targets": len(targets), "mean": None, "max": None,
                                "min": None, "unreachable": [], "path": None}
        if not sources or not targets:
            item["status"] = "missing_endpoint"
            res.append(item)
            continue
        field_ = ctx.field_from_geometries(f"route:{rt.source.kind}:{rt.source.ref}", [g for _, g in sources],
                                           PERSON_RADIUS)
        all_d = [ctx.distance_to(field_, g, PERSON_RADIUS) for _, g in targets]
        dists = [d for d in all_d if math.isfinite(d)]
        item["unreachable"] = [tid for (tid, _), d in zip(targets, all_d) if not math.isfinite(d)]
        if dists:
            item.update(mean=float(np.mean(dists)), max=float(np.max(dists)), min=float(np.min(dists)))
        item["status"] = "ok" if not item["unreachable"] else ("blocked" if not dists else "partial")
        # representative polyline (to the farthest reachable target) for drawing on the plan
        if dists:
            far_idx = int(np.argmax([d if math.isfinite(d) else -1.0 for d in all_d]))
            src_pt = sources[0][1].centroid
            tgt_pt = targets[far_idx][1].centroid
            p = ctx.grid.path((src_pt.x, src_pt.y), (tgt_pt.x, tgt_pt.y), PERSON_RADIUS, snap=2.5)
            if p:
                item["path"] = [(round(x, 2), round(y, 2)) for x, y in p[1]]
        res.append(item)
    return res


def sightlines(ctx: EvalContext, max_seats: int = 4000) -> list[dict[str, Any]]:
    lay = ctx.lay
    targets: list[tuple[str, str, tuple[float, float], float]] = []
    hosts: dict[str, str] = {}  # target id -> object containing it (never blocks its own target)
    target_objs = [o for o in lay.objects if category_props(o.category).sightline_target]
    for o in target_objs:
        targets.append((o.id, o.label or o.category, o.position, target_height(o)))
    for k in lay.key_points:
        if k.kind in ("stage", "screen", "display"):
            host = next((o for o in lay.objects if ctx.footprint(o).contains(Point(k.position))), None)
            if host is not None and host in target_objs:
                continue  # the object itself is already a target
            targets.append((k.id, k.name, k.position, target_height(host) if host is not None else 1.6))
            if host is not None:
                hosts[k.id] = host.id
    if not targets:
        return []
    seats: list[tuple[str, tuple[float, float], float]] = []
    for o in lay.objects:
        for p in seat_positions(o):
            seats.append((o.id, p, o.elevation + SEATED_EYE))
    seats = seats[:max_seats]
    if not seats:
        return [{"target_id": t[0], "target": t[1], "share": None, "seats": 0, "clear": 0, "blocked": []} for t in targets]

    blockers: list[tuple[str, Any, float, float]] = []  # (id, footprint, z_bottom, z_top)
    for o in lay.objects:
        if category_props(o.category).overlay:
            continue
        blockers.append((o.id, ctx.footprint(o), o.elevation, o.elevation + o.size[2]))
    for cid, cpoly in ctx.geo.columns.items():
        blockers.append((cid, cpoly, 0.0, 100.0))
    for w in lay.walls:
        blockers.append((w.id, ctx.geo.walls[w.id], 0.0, w.height))
    tree = STRtree([b[1] for b in blockers])

    out = []
    for tid, tname, tpos, tz in targets:
        clear = 0
        blocked_pts: list[tuple[float, float]] = []
        for sid, spos, sz in seats:
            if sid == tid:
                continue
            line = LineString([spos, tpos])
            length = line.length
            if length < 1e-6:
                clear += 1
                continue
            ok = True
            for k in tree.query(line, predicate="intersects"):
                bid, fp, z0, z1 = blockers[k]
                if bid in (sid, tid) or bid == hosts.get(tid):
                    continue
                seg = line.intersection(fp)
                if seg.is_empty:
                    continue
                # heights of the sight line where it crosses the blocker
                ts = [line.project(Point(c)) / length for c in _coords_of(seg)]
                zmin = min(sz + (tz - sz) * t for t in ts)
                if z1 > zmin and z0 < zmin:
                    ok = False
                    break
            if ok:
                clear += 1
            elif len(blocked_pts) < 500:
                blocked_pts.append((round(spos[0], 2), round(spos[1], 2)))
        total = len([s for s in seats if s[0] != tid])
        out.append({"target_id": tid, "target": tname, "seats": total, "clear": clear,
                    "share": (clear / total) if total else None, "blocked": blocked_pts})
    return out


def target_height(o) -> float:
    """Height of what the audience looks at: a performer on a stage, the middle of a screen."""
    vh = (o.attributes or {}).get("view_height")
    if vh is not None:
        return o.elevation + float(vh)
    if o.category == "stage":
        return o.elevation + min(o.size[2], 1.2) + 1.5
    return o.elevation + o.size[2] * 0.6


def _coords_of(g) -> list[tuple[float, float]]:
    if hasattr(g, "geoms"):
        pts = []
        for part in g.geoms:
            pts.extend(_coords_of(part))
        return pts
    if hasattr(g, "exterior"):
        return list(g.exterior.coords)
    return list(g.coords)


def egress(ctx: EvalContext, occupants: int) -> dict[str, Any] | None:
    """Hydraulic egress estimate: travel time to the nearest exit and queueing time at its clear width."""
    exits = ctx.exit_list
    if not exits:
        return None
    people: list[tuple[float, float]] = []
    for o in ctx.lay.objects:
        people.extend(seat_positions(o))
    for z in ctx.lay.zones:
        if z.standing_density:
            poly = polygon_from_coords(z.polygon).difference(ctx.geo.obstacles)
            n = int(poly.area * z.standing_density)
            if n and not poly.is_empty:
                c = poly.representative_point()
                people.extend([(c.x, c.y)] * n)
    if not people:
        return {"occupants": 0, "evacuation_s": 0.0, "exits": []}
    fields = {op.id: ctx.exit_field(PERSON_RADIUS, op.id) for op, _ in exits}
    from .navigation import point_cell_distance

    assign: dict[str, list[float]] = {op.id: [] for op, _ in exits}
    trapped = 0
    for x, y in people:
        best, best_d = None, math.inf
        for op, _ in exits:
            d = point_cell_distance(fields[op.id], ctx.grid, x, y, PERSON_RADIUS, snap=1.2)
            if d < best_d:
                best, best_d = op.id, d
        if best is None or not math.isfinite(best_d):
            trapped += 1
            continue
        assign[best].append(best_d)
    per_exit = []
    total_time = 0.0
    for op, _ in exits:
        ds = assign[op.id]
        if not ds:
            per_exit.append({"exit_id": op.id, "occupants": 0, "max_travel_m": 0.0, "flow_s": 0.0, "time_s": 0.0})
            continue
        width = max(op.width - 0.15, 0.5)  # clear width after frames
        flow_s = len(ds) / (width * DOOR_FLOW)
        travel_s = max(ds) / WALK_SPEED
        t = max(travel_s, min(ds) / WALK_SPEED + flow_s)
        total_time = max(total_time, t)
        per_exit.append({"exit_id": op.id, "occupants": len(ds), "max_travel_m": max(ds), "flow_s": flow_s,
                         "time_s": t})
    return {"occupants": len(people), "trapped": trapped, "evacuation_s": total_time, "exits": per_exit,
            "model": "hydraulic (SFPE), 1.2 m/s, 1.3 p/m/s"}


def area_metrics(ctx: EvalContext) -> dict[str, float]:
    geo = ctx.geo
    solid = [geo.footprints[o.id] for o in ctx.solid_objects]
    occupied = as_polygonal(unary_union(solid + list(geo.columns.values()))) if solid or geo.columns else None
    floor = geo.floor
    occ_area = float(occupied.intersection(floor).area) if occupied is not None and not floor.is_empty else 0.0
    return {
        "floor_area_m2": float(floor.area),
        "occupied_area_m2": occ_area,
        "free_area_m2": max(float(floor.area) - occ_area, 0.0),
        "circulation_area_m2": ctx.grid.area_with_clearance(PERSON_RADIUS),
    }


def counts(lay: Layout) -> dict[str, Any]:
    return {
        "by_category": dict(Counter(o.category for o in lay.objects)),
        "by_library": dict(Counter(o.library_id or "custom" for o in lay.objects)),
        "objects": len(lay.objects),
        "walls": len(lay.walls),
        "doors": sum(1 for o in lay.openings if o.kind == "door"),
        "exits": sum(1 for o in lay.openings if o.is_exit),
    }
