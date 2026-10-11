from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..jobs.queue import cancel as cancel_job
from ..live import analytics
from ..live.hub import load_live_layout
from ..models import Option, Scenario, SimulationRun, Twin
from ..schemas.api import CalibrateIn, RunIn, RunOut, ScenarioIn, ScenarioOut, ScenarioUpdate, WhatIfIn
from ..schemas.layout import Layout
from ..security import Principal, get_user, require
from ..services import simulation as svc
from ..services.options import create_option
from .deps import option_or_404, run_or_404, scenario_or_404, space_or_404, unprocessable

router = APIRouter(tags=["simulation"])


@router.get("/simulation/templates")
def templates(space_type: str | None = None, p: Principal = Depends(get_user)) -> list[dict]:
    try:
        return svc.template_list(space_type)
    except ImportError as e:  # pragma: no cover
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"simulation engine unavailable: {e}") from None


def _config(template: str, overrides: dict) -> dict:
    try:
        return svc.build_config(template, overrides)
    except (ValueError, ValidationError) as e:
        raise unprocessable("invalid scenario", detail=str(e)) from None


@router.get("/spaces/{space_id}/scenarios", response_model=list[ScenarioOut])
def list_scenarios(space_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)):
    space_or_404(db, p, space_id)
    return list(db.scalars(select(Scenario).where(Scenario.space_id == space_id).order_by(Scenario.created_at.desc())))


@router.post("/spaces/{space_id}/scenarios", response_model=ScenarioOut, status_code=201)
def create_scenario(space_id: str, body: ScenarioIn, p: Principal = Depends(require("sim:run")),
                    db: Session = Depends(get_db)) -> Scenario:
    space_or_404(db, p, space_id)
    opt = option_or_404(db, p, body.option_id)
    if opt.space_id != space_id:
        raise unprocessable("option belongs to another space")
    if body.baseline_scenario_id:
        scenario_or_404(db, p, body.baseline_scenario_id)
    sc = Scenario(space_id=space_id, option_id=opt.id, name=body.name, template=body.template,
                  config=_config(body.template, body.config), baseline_scenario_id=body.baseline_scenario_id,
                  created_by=p.user.id)
    db.add(sc)
    db.commit()
    return sc


@router.get("/scenarios/{scenario_id}", response_model=ScenarioOut)
def get_scenario(scenario_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> Scenario:
    return scenario_or_404(db, p, scenario_id)


@router.patch("/scenarios/{scenario_id}", response_model=ScenarioOut)
def update_scenario(scenario_id: str, body: ScenarioUpdate, p: Principal = Depends(require("sim:run")),
                    db: Session = Depends(get_db)) -> Scenario:
    sc = scenario_or_404(db, p, scenario_id)
    if body.name is not None:
        sc.name = body.name
    if body.option_id is not None:
        opt = option_or_404(db, p, body.option_id)
        if opt.space_id != sc.space_id:
            raise unprocessable("option belongs to another space")
        sc.option_id = opt.id
    if body.config is not None:
        sc.config = _config(sc.template, svc.deep_merge(sc.config, body.config))
    if body.baseline_scenario_id is not None:
        if body.baseline_scenario_id == sc.id:
            raise unprocessable("a scenario cannot be its own baseline")
        sc.baseline_scenario_id = body.baseline_scenario_id or None
    db.commit()
    return sc


@router.delete("/scenarios/{scenario_id}", status_code=204)
def delete_scenario(scenario_id: str, p: Principal = Depends(require("sim:run")), db: Session = Depends(get_db)) -> None:
    sc = scenario_or_404(db, p, scenario_id)
    db.delete(sc)
    db.commit()


@router.post("/scenarios/{scenario_id}/runs", response_model=RunOut, status_code=202)
def run_scenario(scenario_id: str, body: RunIn, p: Principal = Depends(require("sim:run")),
                 db: Session = Depends(get_db)) -> SimulationRun:
    sc = scenario_or_404(db, p, scenario_id)
    opt = db.get(Option, sc.option_id)
    problems = svc.validate_for_layout(sc.template, Layout.model_validate(opt.layout))
    if problems:
        raise unprocessable("the layout cannot be simulated with this template", problems=problems)
    run = svc.start_run(db, sc, p.user.id, body.seeds)
    return run


@router.get("/scenarios/{scenario_id}/runs", response_model=list[RunOut])
def list_runs(scenario_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)):
    scenario_or_404(db, p, scenario_id)
    return list(db.scalars(select(SimulationRun).where(SimulationRun.scenario_id == scenario_id)
                           .order_by(SimulationRun.created_at.desc()).limit(50)))


@router.get("/runs/{run_id}", response_model=RunOut)
def get_run(run_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> SimulationRun:
    run = run_or_404(db, p, run_id)
    if run.status in ("queued", "running") and run.job_id:
        from ..models import Job

        job = db.get(Job, run.job_id)
        if job is not None:
            run.progress = job.progress
    return run


@router.post("/runs/{run_id}/cancel", response_model=RunOut)
def cancel_run(run_id: str, p: Principal = Depends(require("sim:run")), db: Session = Depends(get_db)):
    run = run_or_404(db, p, run_id)
    if run.job_id and run.status in ("queued", "running"):
        cancel_job(db, run.job_id)
        if run.status == "queued":
            run.status = "cancelled"
        db.commit()
    return run


@router.post("/runs/compare")
def compare_runs(body: dict, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> dict:
    """Scenario vs baseline (DT-FR-63): per-KPI deltas and whether the seed ranges overlap."""
    a = run_or_404(db, p, str(body.get("baseline_run_id")))
    b = run_or_404(db, p, str(body.get("run_id")))
    if a.status != "done" or b.status != "done":
        raise HTTPException(status.HTTP_409_CONFLICT, "both runs must be finished")
    _, schemas, _, compare_mod, _ = svc._sim()
    return compare_mod.compare(schemas.SimulationResult.model_validate(a.results),
                               schemas.SimulationResult.model_validate(b.results))


@router.post("/runs/{run_id}/calibrate")
def calibrate(run_id: str, body: CalibrateIn, p: Principal = Depends(require("sim:run")),
              db: Session = Depends(get_db)) -> dict:
    """Calibration report against observed queue/dwell data (manual or from PRD 1 history)."""
    run = run_or_404(db, p, run_id)
    observed = body.observed
    if observed is None and body.from_live:
        sc = db.get(Scenario, run.scenario_id)
        start, end = body.from_live.get("start"), body.from_live.get("end")
        if not start or not end:
            raise unprocessable("from_live needs start and end")
        stats = analytics.period_stats(db, sc.space_id, start, end, load_live_layout(sc.space_id))
        if not stats["samples"]:
            raise unprocessable("no live data in that period")
        observed = {k: v for k, v in {
            "avg_queue_length": stats["avg_queue_length"], "avg_wait_min": stats["avg_wait_min"],
            "avg_dwell_min": stats["avg_dwell_min"], "throughput_per_h": stats["arrivals_per_hour"],
            "peak_occupancy": stats["peak_occupancy"]}.items() if v is not None}
    if not observed:
        raise unprocessable("provide observed metrics or a live period")
    try:
        return svc.calibrate_run(db, run, {**observed, "source": "prd1" if body.from_live else "manual"})
    except (ValueError, ValidationError) as e:
        raise unprocessable(str(e)) from None


@router.get("/spaces/{space_id}/demand")
def demand_from_history(space_id: str, start: datetime, end: datetime, bucket_min: int = 15,
                        p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> dict:
    """Arrival profile from PRD 1 history (DT-FR-61), ready to drop into a scenario's demand."""
    space_or_404(db, p, space_id)
    try:
        times = analytics.arrival_times(db, space_id, start, end, load_live_layout(space_id))
    except ValueError as e:
        raise unprocessable(str(e)) from None
    if not times:
        raise unprocessable("no arrivals recorded in that period")
    from ..sim.demand import profile_from_history

    prof = profile_from_history(times, bucket_min=bucket_min, start=start)
    return {"arrivals": len(times), "demand": prof.model_dump(mode="json")}


@router.post("/spaces/{space_id}/what-if", status_code=202)
def what_if(space_id: str, body: WhatIfIn, p: Principal = Depends(require("sim:run")),
            db: Session = Depends(get_db)) -> dict:
    """Natural-language what-if (DT-FR-65): map the question to option edits and scenario changes, run the
    variant against the baseline and explain the difference."""
    from ..ai.nl_edit import plan_and_apply

    space = space_or_404(db, p, space_id)
    base_opt = option_or_404(db, p, body.option_id)
    if body.scenario_id:
        base_sc = scenario_or_404(db, p, body.scenario_id)
    else:
        tpl = body.template or {"cafe": "cafe_service", "restaurant": "cafe_service", "retail": "retail_checkout",
                                "event": "event_arrival", "warehouse": "warehouse_picking"}.get(space.type)
        if tpl is None:
            raise unprocessable("choose a simulation template for this space type")
        base_sc = Scenario(space_id=space.id, option_id=base_opt.id, name=f"Baseline ({base_opt.name})", template=tpl,
                           config=_config(tpl, {}), created_by=p.user.id)
        db.add(base_sc)
        db.flush()
    layout = Layout.model_validate(base_opt.layout)
    edit_text = svc.strip_question(body.text)
    overrides, scenario_changes = svc.scenario_changes_from_text(body.text, base_sc.config)
    edit = plan_and_apply(layout, edit_text, allow_cloud=not space.is_private_home)
    layout_changed = edit.get("ok") and any(edit["diff"]["summary"].values())
    if not layout_changed and not scenario_changes:
        raise unprocessable("could not turn the question into a layout or staffing change",
                            detail=edit.get("error") or edit.get("explanation"))
    variant_opt = base_opt
    if layout_changed:
        twin = db.get(Twin, base_opt.twin_id)
        variant_opt = create_option(db, twin, f"What-if: {body.text[:80]}", Layout.model_validate(edit["layout"]),
                                    p.user.id, parent_id=base_opt.id, is_temporary=True,
                                    message="natural-language what-if")
    problems = svc.validate_for_layout(base_sc.template, Layout.model_validate(variant_opt.layout))
    if problems:
        raise unprocessable("the edited layout cannot be simulated", problems=problems)
    variant_sc = Scenario(space_id=space.id, option_id=variant_opt.id, name=f"What-if: {body.text[:120]}",
                          template=base_sc.template, config=_config(base_sc.template, svc.deep_merge(base_sc.config, overrides)),
                          baseline_scenario_id=base_sc.id, created_by=p.user.id)
    db.add(variant_sc)
    db.flush()
    recent = datetime.now(timezone.utc) - timedelta(days=7)
    base_opt_now = db.get(Option, base_sc.option_id)
    baseline_run = db.scalar(select(SimulationRun).where(
        SimulationRun.scenario_id == base_sc.id, SimulationRun.status == "done",
        SimulationRun.option_version == base_opt_now.version, SimulationRun.created_at >= recent)
        .order_by(SimulationRun.created_at.desc()))
    if baseline_run is None:
        baseline_run = SimulationRun(scenario_id=base_sc.id, option_id=base_opt_now.id,
                                     option_version=base_opt_now.version, status="queued",
                                     seeds=int(base_sc.config.get("seeds", 10)), config=base_sc.config,
                                     created_by=p.user.id)
        db.add(baseline_run)
        db.flush()
    db.commit()
    run = svc.start_run(db, variant_sc, p.user.id, baseline_run_id=baseline_run.id if baseline_run.status != "done"
                        else None, question=body.text)
    return {"run_id": run.id, "baseline_run_id": baseline_run.id, "scenario_id": variant_sc.id,
            "option_id": variant_opt.id, "layout_edits": edit.get("actions", []), "scenario_changes": scenario_changes,
            "explanation": edit.get("explanation"), "engine": edit.get("engine")}


@router.get("/spaces/{space_id}/simulation-overview")
def overview(space_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> dict:
    space = space_or_404(db, p, space_id)
    runs = db.scalars(select(SimulationRun).join(Scenario, Scenario.id == SimulationRun.scenario_id)
                      .where(Scenario.space_id == space.id).order_by(SimulationRun.created_at.desc()).limit(20))
    return {"recent_runs": [{"id": r.id, "scenario_id": r.scenario_id, "status": r.status,
                             "created_at": r.created_at.isoformat()} for r in runs]}

