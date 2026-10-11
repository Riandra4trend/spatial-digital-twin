"""One call that validates a layout and computes its metrics, level by level."""
from __future__ import annotations

import time
from typing import Any

from ..schemas.layout import Layout
from .constraints import Violation, run_checks
from .context import EvalContext
from .metrics import area_metrics, capacity, counts, default_routes, egress, route_metrics, sightlines


def evaluate_layout(layout: Layout, *, with_sightlines: bool = True, with_egress: bool = True,
                    resolution: float = 0.1) -> dict[str, Any]:
    t0 = time.perf_counter()
    violations: list[Violation] = []
    rule_counts: dict[str, int] = {}
    per_level: list[dict[str, Any]] = []
    routes_out: list[dict[str, Any]] = []
    sight_out: list[dict[str, Any]] = []
    access: dict[str, Any] = {}
    egress_levels: list[dict[str, Any]] = []
    areas_total = {"floor_area_m2": 0.0, "occupied_area_m2": 0.0, "free_area_m2": 0.0, "circulation_area_m2": 0.0}

    cap_total = capacity(layout)
    for lv in layout.levels:
        ctx = EvalContext(layout, lv.id, resolution=resolution)
        cap = capacity(ctx.lay, ctx)
        areas = area_metrics(ctx)
        for k in areas_total:
            areas_total[k] += areas[k]
        v, c, report = run_checks(ctx, cap["total"], areas["floor_area_m2"])
        violations.extend(v)
        for k, n in c.items():
            rule_counts[k] = rule_counts.get(k, 0) + n
        routes = layout.routes or default_routes(ctx.lay)
        lr = route_metrics(ctx, routes)
        for r in lr:
            r["level"] = lv.id
        routes_out.extend(lr)
        if with_sightlines:
            for s in sightlines(ctx):
                s["level"] = lv.id
                sight_out.append(s)
        if with_egress:
            e = egress(ctx, cap["total"])
            if e is not None:
                e["level"] = lv.id
                egress_levels.append(e)
        if report:
            access[lv.id] = report
        per_level.append({"level": lv.id, "capacity": cap, **areas})

    cfg = layout.constraints
    seats = cap_total["seats"]
    floor_area = areas_total["floor_area_m2"]
    code_cap = int(floor_area / cfg.occupant_load_m2) if cfg.occupant_load_m2 and floor_area > 0 else None
    errors = sum(1 for v in violations if v.severity == "error")
    warnings = sum(1 for v in violations if v.severity == "warning")
    metrics = {
        "capacity": cap_total,
        "code_capacity": code_cap,
        **{k: round(v, 3) for k, v in areas_total.items()},
        "m2_per_seat": round(floor_area / seats, 2) if seats else None,
        "counts": counts(layout),
        "routes": routes_out,
        "sightlines": sight_out,
        "accessibility": access,
        "egress": egress_levels,
        "violations": {"total": sum(rule_counts.values()), "errors": errors, "warnings": warnings,
                       "by_rule": rule_counts},
        "levels": per_level,
    }
    return {
        "metrics": metrics,
        "violations": [v.model_dump() for v in violations],
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
    }
