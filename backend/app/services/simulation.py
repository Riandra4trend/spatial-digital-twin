"""What-if simulation runs (DT-FR-60…65) on top of ``app.sim``.

Runs are reproducible: a run stores the option version it simulated and the full scenario config.
"""
from __future__ import annotations

import copy
import logging
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import SessionLocal
from ..jobs.queue import JobContext, enqueue
from ..models import Option, OptionVersion, Scenario, SimulationRun, Space
from ..schemas.layout import Layout

log = logging.getLogger("sdt.sim.service")


def _sim():
    """The simulation modules. Imported by name: ``app.sim`` re-exports functions called ``compare`` and
    ``calibrate`` that would otherwise shadow the submodules."""
    import importlib

    mods = [importlib.import_module(f"app.sim.{m}") for m in ("engine", "schemas", "templates", "compare",
                                                                 "calibration")]
    return tuple(mods)


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def template_list(space_type: str | None = None) -> list[dict[str, Any]]:
    _, _, templates, _, _ = _sim()
    out = []
    for t in templates.TEMPLATES.values():
        if space_type and t.space_types and space_type not in t.space_types:
            continue
        out.append({"id": t.id, "name": t.name, "description": t.description, "space_types": list(t.space_types),
                    "defaults": t.default_config().model_dump(mode="json")})
    return out


def build_config(template_id: str, overrides: dict[str, Any] | None) -> dict[str, Any]:
    _, schemas, templates, _, _ = _sim()
    tpl = templates.TEMPLATES.get(template_id)
    if tpl is None:
        raise ValueError(f"unknown simulation template '{template_id}'")
    merged = deep_merge(tpl.default_config().model_dump(mode="json"), overrides or {})
    merged["template"] = template_id
    return schemas.ScenarioConfig.model_validate(merged).model_dump(mode="json")


def validate_for_layout(template_id: str, layout: Layout) -> list[str]:
    _, _, templates, _, _ = _sim()
    tpl = templates.TEMPLATES.get(template_id)
    if tpl is None:
        return [f"unknown simulation template '{template_id}'"]
    return list(tpl.validate_layout(layout))


def start_run(db: Session, scenario: Scenario, user_id: str | None, seeds: int | None = None, *,
              baseline_run_id: str | None = None, question: str | None = None) -> SimulationRun:
    opt = db.get(Option, scenario.option_id)
    config = dict(scenario.config)
    if seeds:
        config["seeds"] = seeds
    run = SimulationRun(scenario_id=scenario.id, option_id=opt.id, option_version=opt.version, status="queued",
                        seeds=int(config.get("seeds", get_settings().sim_default_seeds)), config=config,
                        created_by=user_id)
    db.add(run)
    db.flush()
    space = db.get(Space, scenario.space_id)
    job = enqueue(db, "sim.run", {"run_id": run.id, "baseline_run_id": baseline_run_id, "question": question},
                  commit=False, org_id=space.org_id if space is not None else None, space_id=scenario.space_id)
    db.flush()  # Job.id is a column default: it only exists after the INSERT
    run.job_id = job.id
    db.commit()
    if get_settings().job_backend == "temporal":  # pragma: no cover
        from ..jobs.temporal_backend import start_job_workflow

        start_job_workflow(job.id, job.resource)
    return run


def _layout_for(db: Session, run: SimulationRun) -> Layout:
    v = db.scalar(select(OptionVersion).where(OptionVersion.option_id == run.option_id,
                                              OptionVersion.version == run.option_version))
    if v is not None:
        return Layout.model_validate(v.layout)
    return Layout.model_validate(db.get(Option, run.option_id).layout)


def _execute(run_id: str, ctx: JobContext | None, lo: float = 0.0, hi: float = 1.0) -> dict[str, Any]:
    engine, schemas, _, _, _ = _sim()
    with SessionLocal() as db:
        run = db.get(SimulationRun, run_id)
        if run is None:
            raise ValueError(f"run {run_id} vanished")
        if run.status == "done" and run.results:
            return run.results
        run.status, run.progress, run.error = "running", 0.0, None
        db.commit()
        layout = _layout_for(db, run)
        config = schemas.ScenarioConfig.model_validate(run.config)
        seeds = list(range(1, run.seeds + 1))

    def progress(p: float, msg: str | None = None) -> None:
        if ctx is not None:
            ctx.progress(lo + (hi - lo) * p, "simulating", msg)

    result = engine.run_scenario(layout, config, seeds=seeds, progress=progress,
                                 workers=get_settings().sim_max_workers)
    data = result.model_dump(mode="json")
    with SessionLocal() as db:
        run = db.get(SimulationRun, run_id)
        run.results = data
        run.status, run.progress, run.completed_at = "done", 1.0, datetime.now(timezone.utc)
        db.commit()
    return data


def run_simulation_job(ctx: JobContext) -> dict[str, Any]:
    _, schemas, _, compare_mod, _ = _sim()
    run_id = ctx.payload["run_id"]
    baseline_id = ctx.payload.get("baseline_run_id")
    question = ctx.payload.get("question")
    if baseline_id:
        ctx.progress(0.02, "baseline", "simulating the baseline first")
        base = _execute(baseline_id, ctx, 0.0, 0.45)
        result = _execute(run_id, ctx, 0.5, 0.95)
    else:
        base = None
        result = _execute(run_id, ctx, 0.0, 0.95)
    with SessionLocal() as db:
        run = db.get(SimulationRun, run_id)
        scenario = db.get(Scenario, run.scenario_id)
        space = db.get(Space, scenario.space_id)
        if base is None and scenario.baseline_scenario_id:
            prev = db.scalar(select(SimulationRun).where(SimulationRun.scenario_id == scenario.baseline_scenario_id,
                                                         SimulationRun.status == "done")
                             .order_by(SimulationRun.completed_at.desc()))
            base = prev.results if prev else None
        comparison = None
        if base is not None:
            comparison = compare_mod.compare(schemas.SimulationResult.model_validate(base),
                                             schemas.SimulationResult.model_validate(result))
            run.results = {**result, "comparison": comparison}
        from ..ai.summaries import summarize_simulation

        run.summary, _ = summarize_simulation(result, comparison, question=question,
                                              private_home=space.is_private_home)
        db.commit()
    ctx.progress(1.0, "done", force=True)
    return {"run_id": run_id}


def on_simulation_job_failed(payload: dict[str, Any], error: str) -> None:
    with SessionLocal() as db:
        for rid in (payload.get("run_id"), payload.get("baseline_run_id")):
            run = db.get(SimulationRun, rid) if rid else None
            if run is not None and run.status != "done":
                run.status = "failed" if "cancel" not in error.lower() else "cancelled"
                run.error = error.splitlines()[0][:2000]
        db.commit()


def calibrate_run(db: Session, run: SimulationRun, observed: dict[str, float]) -> dict[str, Any]:
    _, schemas, _, _, calibration = _sim()
    if run.status != "done" or not run.results:
        raise ValueError("the run has not finished")
    report = calibration.calibrate(schemas.SimulationResult.model_validate(run.results),
                                   schemas.ObservedMetrics.model_validate(observed))
    run.calibration = report if isinstance(report, dict) else report.model_dump(mode="json")
    db.commit()
    return run.calibration


# ------------------------------------------------------------------------------------------- natural-language what-if
_STAFF_WORDS = {
    "cashier": "cashier", "kasir": "cashier", "barista": "barista", "baristas": "barista", "waiter": "waiter",
    "waiters": "waiter", "server": "waiter", "pelayan": "waiter", "staff": "staff", "picker": "picker",
    "pickers": "picker", "packer": "packer", "packers": "packer", "registration": "registration_staff",
    "usher": "registration_staff", "checkout": "cashier",
}
_NUM_WORDS = {"one": 1, "a": 1, "an": 1, "two": 2, "three": 3, "four": 4, "five": 5, "satu": 1, "dua": 2, "tiga": 3}


def scenario_changes_from_text(text: str, config: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Deterministic parsing of staffing / demand changes in a what-if question."""
    t = text.lower()
    staffing = dict((config.get("staffing") or {}).get("counts", config.get("staffing") or {}))
    changes: list[str] = []
    # "add 2 more cashiers", "with 3 baristas" (set), "tambah 1 barista lagi" (add)
    for m in re.finditer(r"(add|hire|tambah(?:kan)?|tambahan)?\s*(\d+|one|a|an|two|three|four|five|satu|dua|tiga)\s+"
                         r"(more|extra|additional|tambahan)?\s*"
                         r"(cashiers?|kasir|baristas?|waiters?|servers?|pelayan|staff|pickers?|packers?|ushers?)"
                         r"(\s+(?:more|lagi|tambahan))?", t):
        n = int(m.group(2)) if m.group(2).isdigit() else _NUM_WORDS[m.group(2)]
        role = _STAFF_WORDS.get(m.group(4).rstrip("s"), _STAFF_WORDS.get(m.group(4), m.group(4)))
        if role not in staffing and role + "s" in staffing:
            role = role + "s"
        cur = int(staffing.get(role, 0))
        increment = bool(m.group(1) or m.group(3) or m.group(5))
        staffing[role] = cur + n if increment else n
        changes.append(f"{role}: {cur} → {staffing[role]}")
    override: dict[str, Any] = {}
    if changes:
        if "counts" in (config.get("staffing") or {}):
            override["staffing"] = {"counts": staffing}
        else:
            override["staffing"] = staffing
    m = re.search(r"(\d+)\s*(?:guests|customers|people|orang|tamu|visitors|pengunjung)", t)
    if m:
        total = int(m.group(1))
        demand = dict(config.get("demand") or {})
        if demand.get("mode") == "window":
            override["demand"] = {"total": total}
        elif demand.get("mode", "rate_table") == "rate_table" and demand.get("segments"):
            # scale every segment so the expected arrivals equal the requested total
            segs = demand["segments"]
            expected = sum(sg["rate_per_h"] * (sg["end_min"] - sg["start_min"]) / 60 for sg in segs)
            if expected > 0:
                f = total / expected
                override["demand"] = {"segments": [{**sg, "rate_per_h": round(sg["rate_per_h"] * f, 3)} for sg in segs]}
        if "demand" in override:
            changes.append(f"demand → {total} arrivals")
    return override, changes


def strip_question(text: str) -> str:
    t = text.strip().rstrip("?")
    t = re.sub(r"^(what happens|what if|what would happen|apa yang terjadi|bagaimana jika|gimana kalau)\s*(if|jika|kalau)?\s*"
               r"(i|we|kita|saya)?\s*", "", t, flags=re.I)
    return t.strip()
