"""Scenario vs baseline (DT-FR-63): per-KPI differences, better/worse and significance.

* Values compared are the medians over seeds; ``delta`` = scenario − baseline, ``delta_pct`` relative to the
  baseline (``None`` when the baseline is 0).
* ``direction``: ``better`` / ``worse`` from the KPI's ``higher_is_better`` flag, ``changed`` for KPIs where neither
  direction is better (utilisation, dwell), ``same`` when the difference is under ``same_tol_pct`` %.
* ``significant``: the likely ranges (p10–p90 over seeds) do not overlap. Running both scenarios with the same seeds
  (the default) gives every scenario the same customers, so differences come from the option, not from luck.
"""
from __future__ import annotations

from typing import Any

from .schemas import KpiRange, SimulationResult


def _fmt(v: float | None, unit: str) -> str:
    if v is None:
        return "n/a"
    txt = f"{v:,.1f}" if abs(v) < 1000 else f"{v:,.0f}"
    return f"{txt} {unit}".strip()


def compare_kpi(base: KpiRange, scen: KpiRange, same_tol_pct: float = 1.0) -> dict[str, Any]:
    out: dict[str, Any] = {
        "label": base.label, "unit": base.unit, "higher_is_better": base.higher_is_better,
        "baseline": base.median, "scenario": scen.median,
        "baseline_range": [base.p10, base.p90], "scenario_range": [scen.p10, scen.p90],
        "delta": None, "delta_pct": None, "direction": "n/a", "significant": False,
    }
    if base.median is None or scen.median is None:
        return out
    delta = scen.median - base.median
    pct = None if abs(base.median) < 1e-12 else 100.0 * delta / abs(base.median)
    scale = max(abs(base.median), abs(scen.median))
    same = abs(delta) <= max(1e-9, same_tol_pct / 100.0 * scale)
    if same:
        direction = "same"
    elif base.higher_is_better is None:
        direction = "changed"
    else:
        direction = "better" if (delta > 0) == base.higher_is_better else "worse"
    significant = False
    if not same and None not in (base.p10, base.p90, scen.p10, scen.p90):
        significant = scen.p90 < base.p10 or scen.p10 > base.p90  # type: ignore[operator]
    out.update(delta=round(delta, 4), delta_pct=None if pct is None else round(pct, 2), direction=direction,
               significant=bool(significant))
    return out


def compare(baseline: SimulationResult, scenario: SimulationResult, *, same_tol_pct: float = 1.0
            ) -> dict[str, Any]:
    """Compare two simulation results KPI by KPI (see the module docstring)."""
    notes: list[str] = []
    if baseline.template != scenario.template:
        notes.append(f"Different templates ({baseline.template} vs {scenario.template}); only shared KPIs are "
                     f"compared.")
    if baseline.seeds != scenario.seeds:
        notes.append("The scenarios used different seeds, so differences include random variation; run both with "
                     "the same seeds for a sharper comparison.")
    if baseline.config.demand != scenario.config.demand:
        notes.append("The demand profiles differ between the scenarios.")
    if baseline.duration_min != scenario.duration_min or baseline.warmup_min != scenario.warmup_min:
        notes.append("The scenarios cover different durations or warm-up periods.")
    rows = {name: compare_kpi(kb, scenario.kpis[name], same_tol_pct)
            for name, kb in baseline.kpis.items() if name in scenario.kpis}
    better = [k for k, r in rows.items() if r["direction"] == "better"]
    worse = [k for k, r in rows.items() if r["direction"] == "worse"]
    sig_better = [k for k in better if rows[k]["significant"]]
    sig_worse = [k for k in worse if rows[k]["significant"]]

    def sentence(name: str) -> str:
        r = rows[name]
        pct = f" ({r['delta_pct']:+.0f} %)" if r["delta_pct"] is not None else ""
        return (f"{r['label']}: {_fmt(r['baseline'], r['unit'])} → {_fmt(r['scenario'], r['unit'])}{pct}, "
                f"{r['direction']}{' (significant)' if r['significant'] else ''}")

    ranked = sorted(sig_better + sig_worse, key=lambda k: -abs(rows[k]["delta_pct"] or 0.0))
    headline = [sentence(k) for k in ranked[:5]]
    if not headline:
        headline = ["No KPI differs beyond the seed-to-seed variation (p10–p90 ranges overlap)."]
    return {
        "baseline": {"name": baseline.scenario_name, "template": baseline.template, "seeds": baseline.seeds},
        "scenario": {"name": scenario.scenario_name, "template": scenario.template, "seeds": scenario.seeds},
        "kpis": rows,
        "summary": {"better": better, "worse": worse, "significant_better": sig_better,
                    "significant_worse": sig_worse,
                    "same": [k for k, r in rows.items() if r["direction"] == "same"]},
        "headline": headline,
        "notes": notes,
    }
