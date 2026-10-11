"""Auto-generated options (DT-FR-46): the optimiser proposes layouts that meet the constraints, e.g. "most seats
with ≥ 1.2 m aisles".

Candidates come from several lattice phases and orientations over the free floor (doors and exits kept clear);
OR-Tools CP-SAT picks the largest conflict-free subset (no two items closer than the aisle). Each proposal is then
repaired until the wheelchair/egress checks pass and stored as an option with its metrics.
"""
from __future__ import annotations

import logging
import math
from typing import Any

import numpy as np
from shapely.strtree import STRtree

from ..db import SessionLocal
from ..geometry.evaluate import evaluate_layout
from ..geometry.placement import _footprint, facing_rotation, free_region, grid_candidates
from ..geometry.shapes import polygon_from_coords
from ..jobs.queue import JobContext
from ..library.catalog import LibraryItem, get_item
from ..models import Option, Twin
from ..schemas.layout import Layout, LayoutObject, new_id

log = logging.getLogger("sdt.optimizer")


def candidates(area, item: LibraryItem, gap: float, thetas: list[float], stagger: bool) -> list[tuple[float, float, float]]:
    w, d, _ = item.size
    out: list[tuple[float, float, float]] = []
    for th in thetas:
        pts = grid_candidates(area, w, d, gap, th, item.shape, phases=3)
        out += [(x, y, th) for x, y in pts]
        if stagger:
            # hexagonal-ish packing: shift alternate rows by half a pitch (fits more round tables)
            pts2 = grid_candidates(area, w, d * math.sqrt(3) / 2, gap, th, item.shape, phases=3)
            out += [(x, y, th) for x, y in pts2]
    seen, uniq = set(), []
    for x, y, th in out:
        k = (round(x, 2), round(y, 2), round(th, 3))
        if k not in seen:
            seen.add(k)
            uniq.append((x, y, th))
    return uniq


def solve(cands: list[tuple[float, float, float]], item: LibraryItem, gap: float, target_count: int | None,
          weights: np.ndarray, time_limit: float = 10.0) -> list[int]:
    w, d, _ = item.size
    fps = [_footprint(w, d, item.shape, x, y, th) for x, y, th in cands]
    tree = STRtree(fps)
    pairs = tree.query([f.buffer(gap - 1e-3, quad_segs=4) for f in fps], predicate="intersects")
    conflicts = {(int(i), int(j)) for i, j in zip(*pairs) if i < j}
    try:
        from ortools.sat.python import cp_model
    except ImportError:
        return _greedy(len(cands), conflicts, weights, target_count)
    m = cp_model.CpModel()
    x = [m.NewBoolVar(f"x{i}") for i in range(len(cands))]
    for i, j in conflicts:
        m.AddBoolOr([x[i].Not(), x[j].Not()])
    if target_count is not None:
        m.Add(sum(x) <= target_count)
    scale = 1000
    m.Maximize(sum(int(scale * 10) * xi for xi in x) + sum(int(scale * wt) * xi for xi, wt in zip(x, weights)))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 8
    status = solver.Solve(m)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return _greedy(len(cands), conflicts, weights, target_count)
    return [i for i in range(len(cands)) if solver.Value(x[i])]


def _greedy(n: int, conflicts: set[tuple[int, int]], weights: np.ndarray, target: int | None) -> list[int]:
    nb: dict[int, set[int]] = {i: set() for i in range(n)}
    for i, j in conflicts:
        nb[i].add(j)
        nb[j].add(i)
    chosen: list[int] = []
    blocked: set[int] = set()
    for i in sorted(range(n), key=lambda k: (len(nb[k]), -weights[k])):
        if i in blocked:
            continue
        chosen.append(i)
        blocked |= nb[i] | {i}
        if target is not None and len(chosen) >= target:
            break
    return chosen


def repair(layout: Layout, new_ids: set[str], max_rounds: int = 30) -> tuple[Layout, dict[str, Any]]:
    """Remove generated items involved in hard violations (wheelchair, exits, egress) until the layout passes."""
    for _ in range(max_rounds):
        ev = evaluate_layout(layout, with_sightlines=False)
        bad = [v for v in ev["violations"] if v["severity"] == "error" and set(v["element_ids"]) & new_ids]
        hard = [v for v in ev["violations"] if v["severity"] == "error" and v["rule"] in ("accessible_share",)]
        if not bad and not hard:
            return layout, ev
        culprits = {i for v in bad for i in v["element_ids"] if i in new_ids}
        if not culprits and hard:
            culprits = set(list(new_ids)[:1])
        layout = layout.model_copy(update={"objects": [o for o in layout.objects if o.id not in culprits]})
        new_ids -= culprits
    return layout, evaluate_layout(layout, with_sightlines=False)


def generate(base: Layout, item: LibraryItem, *, count: int | None, gap: float, zone_polygon=None,
             keep_existing: bool = True, n_options: int = 3) -> list[tuple[str, Layout, dict[str, Any]]]:
    lay = base if keep_existing else base.model_copy(update={"objects": [o for o in base.objects
                                                                          if o.category != item.category]})
    area = free_region(lay, gap, zone_polygon)
    if area.is_empty:
        return []
    targets = [k.position for k in lay.key_points if k.kind in ("stage", "screen", "display")]
    targets += [o.position for o in lay.objects if o.category in ("stage", "screen")]
    c = area.centroid
    facing = targets[0] if targets else None
    strategies: list[tuple[str, list[float], bool]] = [("grid", [0.0], False)]
    if facing is not None:
        th = facing_rotation((c.x, c.y), facing)
        strategies.append(("facing " + ("stage" if targets else "target"), [th], False))
    strategies.append(("staggered", [0.0, math.pi / 2], True))
    strategies.append(("diagonal", [math.pi / 4], False))
    out = []
    for name, thetas, stagger in strategies[:n_options]:
        cands = candidates(area, item, gap, thetas, stagger)
        if not cands:
            continue
        if facing is not None:
            dist = np.array([math.dist((x, y), facing) for x, y, _ in cands])
            weights = 1.0 - dist / (dist.max() + 1e-9)
        else:
            dist = np.array([math.dist((x, y), (c.x, c.y)) for x, y, _ in cands])
            weights = 1.0 - dist / (dist.max() + 1e-9)
        chosen = solve(cands, item, gap, count, weights)
        objs = []
        for k, i in enumerate(chosen):
            x, y, th = cands[i]
            rot = facing_rotation((x, y), facing) if (facing is not None and item.shape == "round") else th
            objs.append(LayoutObject(id=new_id("obj"), library_id=item.id, category=item.category,
                                     label=f"{item.name.split(' ')[0]} {k + 1}", position=(round(x, 3), round(y, 3)),
                                     rotation=rot, size=item.size, shape=item.shape, seats=item.seats,
                                     source="generated", material={"color": item.color}))
        candidate_layout = lay.model_copy(update={"objects": [*lay.objects, *objs]})
        fixed, ev = repair(candidate_layout, {o.id for o in objs})
        out.append((name, fixed, ev))
    return out


def generate_options_job(ctx: JobContext) -> dict[str, Any]:
    from ..services.options import create_option

    p = ctx.payload
    item = get_item(p["library_id"])
    with SessionLocal() as db:
        twin = db.get(Twin, p["twin_id"])
        if p.get("base_option_id"):
            base_opt = db.get(Option, p["base_option_id"])
        else:
            base_opt = db.query(Option).filter(Option.twin_id == twin.id, Option.is_baseline.is_(True)).first()
        base = Layout.model_validate(base_opt.layout if base_opt else twin.layout)
    gap = float(p.get("min_aisle") or base.constraints.min_aisle)
    zone = None
    if p.get("zone_id"):
        z = next((z for z in base.zones if z.id == p["zone_id"]), None)
        if z is None:
            raise ValueError("zone not found")
        zone = polygon_from_coords(z.polygon)
    ctx.progress(0.1, "optimising", "placing candidates")
    count = p.get("count") if p.get("objective") == "target_count" else None
    proposals = generate(base, item, count=count, gap=gap, zone_polygon=zone,
                         keep_existing=bool(p.get("keep_existing", True)), n_options=int(p.get("n_options", 3)))
    created = []
    for k, (name, lay, ev) in enumerate(proposals):
        seats = ev["metrics"]["capacity"]["total"]
        with SessionLocal() as db:  # one short transaction per option; progress is reported outside it
            twin = db.get(Twin, p["twin_id"])
            opt = create_option(db, twin, f"Auto {chr(65 + k)}: {name} ({seats} seats)", lay, p.get("user_id"),
                                parent_id=base_opt.id if base_opt else None,
                                notes=f"Generated: {item.name}, aisles ≥ {gap:.2f} m, objective {p.get('objective')}",
                                message="auto-generated")
            opt.metrics = {"metrics": ev["metrics"], "violations_list": ev["violations"]}
            opt.metrics_version = opt.version
            db.commit()
            created.append({"option_id": opt.id, "name": opt.name, "capacity": seats,
                            "violations": ev["metrics"]["violations"]["errors"]})
        ctx.progress(0.2 + 0.8 * (k + 1) / max(len(proposals), 1), "optimising", f"option {k + 1} ready")
    if not created:
        raise ValueError("no free floor area for these items with the requested aisle width")
    return {"options": created}
