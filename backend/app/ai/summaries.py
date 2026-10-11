"""Written summaries of option comparisons and simulation runs (DT-FR-45, DT-FR-65).

Gemini (``gemini-3.5-flash-lite``) only rewrites numbers it is given as plain language; the deterministic
summary below is always computed first and is used when Gemini is unavailable or not allowed.
"""
from __future__ import annotations

import json
from typing import Any

from ..config import get_settings
from .gemini import GeminiUnavailable, check_policy, generate_text

SYSTEM = (
    "You write short, factual summaries for space owners and approvers. Use ONLY the numbers in the JSON. "
    "Do not invent numbers, sizes or causes. 4-7 sentences, plain language, mention trade-offs and any rule "
    "violations, and end with a one-sentence recommendation."
)


def _fmt(v: Any, unit: str = "") -> str:
    if v is None:
        return "n/a"
    if isinstance(v, float):
        return f"{v:,.1f}{unit}"
    return f"{v}{unit}"


def option_facts(name: str, metrics: dict[str, Any]) -> dict[str, Any]:
    routes = {r["name"]: (round(r["mean"], 1) if r.get("mean") is not None else None) for r in metrics.get("routes", [])}
    sight = [s for s in metrics.get("sightlines", []) if s.get("share") is not None]
    return {
        "option": name,
        "capacity": metrics.get("capacity", {}).get("total"),
        "seats": metrics.get("capacity", {}).get("seats"),
        "free_area_m2": round(metrics.get("free_area_m2", 0.0), 1),
        "floor_area_m2": round(metrics.get("floor_area_m2", 0.0), 1),
        "errors": metrics.get("violations", {}).get("errors", 0),
        "warnings": metrics.get("violations", {}).get("warnings", 0),
        "violations_by_rule": metrics.get("violations", {}).get("by_rule", {}),
        "mean_walk_m": routes,
        "sightline_share": round(sight[0]["share"], 2) if sight else None,
        "evacuation_s": round(metrics["egress"][0]["evacuation_s"], 0) if metrics.get("egress") else None,
    }


def deterministic_option_summary(facts: list[dict[str, Any]]) -> str:
    if not facts:
        return "No options to summarise."
    parts = []
    base = facts[0]
    for f in facts:
        line = (f"{f['option']}: capacity {_fmt(f['capacity'])}, free floor {_fmt(f['free_area_m2'], ' m²')} of "
                f"{_fmt(f['floor_area_m2'], ' m²')}, {f['errors']} rule violation(s) and {f['warnings']} warning(s)")
        if f is not base and base["capacity"] is not None and f["capacity"] is not None:
            d = f["capacity"] - base["capacity"]
            line += f" ({'+' if d >= 0 else ''}{d} seats vs {base['option']})"
        if f.get("sightline_share") is not None:
            line += f"; {f['sightline_share']:.0%} of seats see the stage/screen"
        if f.get("evacuation_s") is not None:
            line += f"; estimated evacuation {f['evacuation_s']:.0f} s"
        parts.append(line + ".")
    ok = [f for f in facts if f["errors"] == 0]
    pool = ok or facts
    best = max(pool, key=lambda f: ((f["capacity"] or 0), f["free_area_m2"]))
    if ok:
        rec = f"Recommendation: {best['option']} offers the most capacity without rule violations."
    else:
        rec = (f"Recommendation: every option has rule violations; fix them before approval. "
               f"{best['option']} has the most capacity.")
    return " ".join(parts) + " " + rec


def summarize_options(facts: list[dict[str, Any]], *, private_home: bool = False) -> tuple[str, str]:
    base = deterministic_option_summary(facts)
    if not get_settings().gemini_api_key:
        return base, "rules"
    try:
        check_policy(private_home=private_home)
        text = generate_text(get_settings().gemini_model_lite,
                             "Summarise these layout options for an approver:\n" + json.dumps(facts, indent=1),
                             system=SYSTEM)
        return text, "gemini"
    except GeminiUnavailable:
        return base, "rules"


def deterministic_sim_summary(result: dict[str, Any], comparison: dict[str, Any] | None = None) -> str:
    k = result.get("kpis", {})

    def rng(name: str, unit: str = "") -> str:
        v = k.get(name)
        if not isinstance(v, dict):
            return "n/a"
        return f"{_fmt(v.get('median'), unit)} (range {_fmt(v.get('p10'))}–{_fmt(v.get('p90'), unit)})"

    def label(name: str) -> str:
        v = k.get(name)
        return (v.get("label") if isinstance(v, dict) and v.get("label") else name.replace("_", " "))

    def unit(name: str) -> str:
        v = k.get(name)
        u = v.get("unit") if isinstance(v, dict) else None
        return f" {u}" if u and u != "%" else (u or "")

    parts = []
    headline = ("throughput_per_h", "avg_wait_min", "max_queue_len", "peak_occupancy", "lost_total",
                "orders_per_h", "time_to_seat_p90_min")
    for key in headline:
        if key in k:
            parts.append(f"{label(key)}: {rng(key, unit(key))}")
    if not parts:
        parts = [f"{label(n)}: {rng(n, unit(n))}" for n in list(k)[:5]]
    text = f"Simulated over {result.get('seeds') and len(result['seeds']) or 'several'} random seeds — " + "; ".join(parts) + "."
    if comparison:
        summ = comparison.get("summary", {})
        better, worse = summ.get("significant_better", []), summ.get("significant_worse", [])
        if better:
            text += " Clearly better than the baseline on: " + ", ".join(label(b) for b in better) + "."
        if worse:
            text += " Clearly worse on: " + ", ".join(label(w) for w in worse) + "."
        if not better and not worse:
            text += " Differences from the baseline are within the random variation between seeds."
    return text


def summarize_simulation(result: dict[str, Any], comparison: dict[str, Any] | None = None, *,
                         question: str | None = None, private_home: bool = False) -> tuple[str, str]:
    base = deterministic_sim_summary(result, comparison)
    if not get_settings().gemini_api_key:
        return base, "rules"
    payload = {"question": question, "kpis": result.get("kpis"), "comparison_vs_baseline": comparison,
               "warnings": result.get("warnings")}
    try:
        check_policy(private_home=private_home)
        text = generate_text(get_settings().gemini_model_lite,
                             "Explain this what-if simulation result:\n" + json.dumps(payload, default=str)[:30000],
                             system=SYSTEM)
        return text, "gemini"
    except GeminiUnavailable:
        return base, "rules"
