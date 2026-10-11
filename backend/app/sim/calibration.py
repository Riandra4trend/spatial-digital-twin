"""Calibration report (DT-FR-63): the simulated baseline against what was observed in the real space.

For every observed value (PRD 1 analytics or entered by hand) the simulated median of the matching KPI is compared:
``error_pct = (simulated − observed) / observed × 100``; a metric passes when ``|error_pct| <= 15``. The baseline is
calibrated when every observed target passes: queue length, wait and dwell (throughput and peak occupancy are
reported for information). For each miss the report gives concrete
tuning suggestions computed from the scenario itself, e.g. the service time that would make the cashier busy enough
to produce the observed queue.

How the queue suggestion is computed: queues grow steeply with how busy the server is. Using the standard
multi-server approximation ``Lq ≈ ρ^√(2(c+1)) / (1 − ρ)`` (c servers busy a share ρ of the time), we find the
utilisation ρ* that turns the simulated queue into the observed one and scale the service time by ρ*/ρ.
"""
from __future__ import annotations

import math
from typing import Any

from .schemas import ObservedMetrics, SimulationResult
from .templates import get_template

TOLERANCE_PCT = 15.0
TARGETS = ("avg_queue_length", "avg_wait_min", "avg_dwell_min")
LABELS = {
    "avg_queue_length": ("Average queue length", "people"),
    "avg_wait_min": ("Average wait", "min"),
    "avg_dwell_min": ("Average dwell / time in venue", "min"),
    "throughput_per_h": ("Throughput", "per hour"),
    "peak_occupancy": ("Peak occupancy", "people"),
}


def _queue_shape(rho: float, servers: int) -> float:
    rho = min(max(rho, 1e-6), 0.999)
    return rho ** math.sqrt(2.0 * (servers + 1)) / (1.0 - rho)


def target_utilization(rho_now: float, servers: int, ratio: float) -> float:
    """Utilisation at which the queue would be ``ratio`` × today's (multi-server approximation, bisection)."""
    goal = _queue_shape(rho_now, servers) * ratio
    lo, hi = 1e-4, 0.995
    for _ in range(80):
        mid = (lo + hi) / 2.0
        if _queue_shape(mid, servers) < goal:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def _queue_hints(result: SimulationResult, observed_field: str, sim: float, obs: float) -> list[str]:
    template = get_template(result.template)
    role, key = template.primary_role, template.primary_service
    cfg = result.config
    if role is None or key is None or key not in cfg.service:
        return []
    util = result.kpis.get(f"utilization_{role}")
    servers = max(1, cfg.staffing.max_count(role, cfg.duration_min))
    dist = cfg.service[key]
    what = "queue" if observed_field == "avg_queue_length" else "wait"
    if util is None or util.median is None or util.median <= 0 or sim <= 0:
        direction = "longer" if obs > sim else "shorter"
        return [f"The simulated {what} is {'shorter' if obs > sim else 'longer'} than observed: try a {direction} "
                f"'{key}' time ({dist.describe()}) or check the number of {role}s on duty in the observed period."]
    rho = util.median / 100.0
    rho_t = target_utilization(rho, servers, obs / sim)
    factor = rho_t / rho
    unit = {"s": "s", "min": "min"}.get(dist.unit, dist.unit)
    hints = [f"To match the observed {what}, the {role}s would need to be busy about {rho_t * 100:.0f} % of the time "
             f"(simulated {rho * 100:.0f} %): scale the '{key}' time by ×{factor:.2f} (mean "
             f"{dist.mean_value():.0f} → {dist.mean_value() * factor:.0f} {unit})."]
    if obs > sim:
        who = f"the {role}" if servers == 1 else f"all {servers} {role}s"
        hints.append(f"Or check whether {who} really served customers all the time during the observed period "
                     f"(breaks, other tasks).")
    else:
        hints.append("Or check whether demand in the observed period was lower than in the scenario.")
    return hints


def _generic_hints(result: SimulationResult, observed_field: str, sim: float, obs: float) -> list[str]:
    ratio = obs / sim if sim else math.inf
    if observed_field == "throughput_per_h":
        hints = [f"Scale the demand by ×{ratio:.2f} (throughput follows the people who arrive and are served)."]
        lost = result.kpis.get("lost_pct")
        if lost is not None and lost.median is not None and lost.median > 5 and obs > sim:
            hints.append(f"{lost.median:.0f} % of people are lost in the simulation: if fewer leave in reality, "
                         f"raise the balking threshold or the patience.")
        return hints
    if observed_field == "peak_occupancy":
        return [f"Scale the peak-hour demand by about ×{ratio:.2f}, or adjust how long people stay (dwell)."]
    if observed_field == "avg_dwell_min":
        return [f"People stay {abs(obs - sim):.1f} min {'longer' if obs > sim else 'shorter'} in reality: adjust "
                f"the longest stage of the visit (seated dwell, browsing or service times)."]
    return []


def calibrate(result: SimulationResult, observed: ObservedMetrics, tolerance_pct: float = TOLERANCE_PCT
              ) -> dict[str, Any]:
    """Compare simulated medians with observed values (see the module docstring)."""
    template = get_template(result.template)
    rows: list[dict[str, Any]] = []
    suggestions: list[str] = []
    for field, kpi_name in template.calibration_map.items():
        obs = getattr(observed, field, None)
        if obs is None:
            continue
        label, unit = LABELS[field]
        kpi = result.kpis.get(kpi_name)
        sim = kpi.median if kpi is not None else None
        row: dict[str, Any] = {"metric": field, "label": label, "unit": unit, "kpi": kpi_name,
                               "observed": obs, "simulated": sim,
                               "simulated_range": [kpi.p10, kpi.p90] if kpi is not None else None,
                               "target": field in TARGETS}
        if sim is None:
            row.update(error_pct=None, within_tolerance=False, observed_in_range=False, status="not_simulated",
                       suggestions=[])
            rows.append(row)
            continue
        if obs > 0:
            err = 100.0 * (sim - obs) / obs
        else:
            err = 0.0 if abs(sim) < 1e-9 else math.inf
        ok = abs(err) <= tolerance_pct
        in_range = kpi is not None and kpi.p10 is not None and kpi.p90 is not None and kpi.p10 <= obs <= kpi.p90
        hints: list[str] = []
        if not ok:
            if field in ("avg_queue_length", "avg_wait_min"):
                hints = _queue_hints(result, field, sim, obs)
            else:
                hints = template.tuning_hints(result, field, sim, obs) or _generic_hints(result, field, sim, obs)
        row.update(error_pct=round(err, 1) if math.isfinite(err) else None, within_tolerance=ok,
                   observed_in_range=bool(in_range), status="pass" if ok else "fail", suggestions=hints)
        rows.append(row)
        suggestions += [h for h in hints if h not in suggestions]
    targets = [r for r in rows if r["target"]]
    if not targets:
        status = "insufficient_data"
        summary = ("Calibration needs an observed queue length, wait or dwell time (the ±15 % targets); "
                   "the other metrics are shown for information.")
    else:
        passed = all(r["within_tolerance"] for r in targets)
        status = "pass" if passed else "fail"
        n_ok = sum(1 for r in targets if r["within_tolerance"])
        summary = (f"{n_ok} of {len(targets)} calibration targets within ±{tolerance_pct:g} % of the observed "
                   f"values." + ("" if passed else " Apply the suggestions to the baseline and re-run."))
    return {
        "status": status,
        "passed": status == "pass",
        "tolerance_pct": tolerance_pct,
        "metrics": rows,
        "suggestions": suggestions,
        "summary": summary,
        "observed": observed.model_dump(mode="json"),
        "template": result.template,
        "engine_version": result.engine_version,
    }
