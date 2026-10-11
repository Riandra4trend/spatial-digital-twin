"""Simulation engine (DT-FR-60..64): one seed with :func:`run_single`, a whole scenario with :func:`run_scenario`.

``run_scenario`` validates the layout for the template, builds the simulation geometry **once** in this process,
then runs the seeds in parallel worker processes (``ProcessPoolExecutor``; the geometry is sent once per worker as
plain data) and aggregates the KPIs into ranges. It falls back to running the seeds one after another when
``workers == 1`` or when worker processes cannot be started (e.g. restricted sandboxes).

Every number in a result comes from the simulation; nothing is estimated by a language model.
"""
from __future__ import annotations

import math
import multiprocessing
import os
import pickle
import time
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from typing import Any

from ..schemas.layout import Layout
from .aggregate import aggregate
from .crowd import find_hotspots
from .geometry import SimGeometry, build_geometry
from .movement import crowd_check
from .runtime import SimRuntime
from .schemas import (
    Heatmap, Hotspot, RunResult, ScenarioConfig, ScenarioValidationError, SimulationResult, clock_label,
)
from .templates import Template, get_template

DEFAULT_MAX_WORKERS = 8
PARALLEL_MIN_WORK_S = 4.0   # below this much remaining work, starting worker processes costs more than it saves
Progress = Callable[[float, str], None]


# --------------------------------------------------------------------------------------------------------------
# preparation
# --------------------------------------------------------------------------------------------------------------
def prepare(layout: Layout, config: ScenarioConfig) -> tuple[Template, ScenarioConfig, SimGeometry, list[str]]:
    """Resolve the config, validate layout + config and build the geometry.

    Raises :class:`ScenarioValidationError` with human-readable problems.
    """
    # re-validate: configs built with ``model_copy(update=...)`` may carry plain dicts for nested models
    config = ScenarioConfig.model_validate(dict(config))
    template = get_template(config.template)
    cfg, notes = template.resolve_config(config)
    problems = template.validate_layout(layout, cfg) + template.validate_config(cfg)
    if problems:
        raise ScenarioValidationError(problems)
    geom = build_geometry(layout, template.geometry_options(cfg), cfg.level_id)
    errors = geom.errors + template.validate_geometry(geom)
    if errors:
        raise ScenarioValidationError(errors)
    if layout.space_type not in template.space_types and layout.space_type != "other":
        notes.append(f"{template.name} is meant for {', '.join(template.space_types)} layouts; this layout is "
                     f"'{layout.space_type}'.")
    expected = cfg.demand.expected_people(cfg.duration_min)
    if cfg.demand.end_min() > cfg.duration_min + 1e-9:
        notes.append(f"The demand profile continues after the {cfg.duration_min:g}-minute scenario; later "
                     f"arrivals are not simulated.")
    if expected <= 0:
        notes.append("The demand profile brings nobody within the scenario duration.")
    if cfg.movement == "jupedsim":
        from .movement import jupedsim_available

        if not jupedsim_available():
            notes.append("JuPedSim is not installed: walking and the evacuation check use the grid model.")
    return template, cfg, geom, notes


def _clean(v: Any) -> float | None:
    if v is None:
        return None
    f = float(v)
    return round(f, 4) if math.isfinite(f) else None


def simulate(geom: SimGeometry, cfg: ScenarioConfig, template: Template, seed: int) -> RunResult:
    """Run one seed on prepared geometry and a resolved config (deterministic for a given seed)."""
    t0 = time.perf_counter()
    rt = SimRuntime(geom, cfg, seed)
    state = template.setup(rt)
    rt.run()
    kpis = template.collect(rt, state)
    crowd = rt.crowd.summarize(rt.end_s, rt.warmup_s)
    kpis["peak_density_p_m2"] = crowd.peak_walkway
    kpis["peak_standing_density_p_m2"] = crowd.peak_standing
    kpis["door_peak_density_p_m2"] = crowd.door_peak
    series = template.series(rt, state)
    series["crowd_density"] = crowd.minute_max
    start = cfg.demand.start_time
    hotspots = []
    for h in find_hotspots(crowd.peak, crowd.standing, geom.density, landmarks=geom.landmarks):
        minute = int(crowd.peak_minute[h["cell"]])
        hotspots.append(Hotspot(x=h["x"], y=h["y"], peak_density=h["peak_density"], los=h["los"], kind=h["kind"],
                                near=h["near"], minute=minute, clock=clock_label(start, minute),
                                congested_minutes=float(crowd.congested_minutes[h["cell"]])))
    g = geom.density
    heatmap = Heatmap(origin=g.origin, cell=g.cell, cols=g.cols, rows=g.rows,
                      values=[round(float(v), 3) for v in crowd.peak.tolist()],
                      max=round(float(crowd.peak.max()) if crowd.peak.size else 0.0, 3),
                      standing=[int(b) for b in crowd.standing.tolist()],
                      peak_minute=[int(m) for m in crowd.peak_minute.tolist()])
    for q in rt.queues:
        if q.nodes and q.overflow_peak > 0:
            rt.warn(f"The {q.name} queue outgrew its {len(q.cells)} standing places (up to {q.overflow_peak} more "
                    f"people crowding its end); mark a larger queue zone to see where they would stand.")
    return RunResult(
        seed=seed, kpis={k: _clean(v) for k, v in kpis.items()},
        series={k: [round(float(x), 3) for x in v] for k, v in series.items()},
        hotspots=hotspots, heatmap=heatmap, congested_minutes=[float(x) for x in crowd.congested_minutes.tolist()],
        events=rt.events, truncated=rt.truncated, warnings=list(rt.warnings),
        elapsed_s=round(time.perf_counter() - t0, 4))


def run_single(layout_dict: dict[str, Any] | Layout, config_dict: dict[str, Any] | ScenarioConfig, seed: int, *,
               geometry: SimGeometry | None = None) -> RunResult:
    """One seed of one scenario. Deterministic: the same inputs and seed always give the same result."""
    cfg = config_dict if isinstance(config_dict, ScenarioConfig) else ScenarioConfig.model_validate(config_dict)
    if geometry is None:
        layout = layout_dict if isinstance(layout_dict, Layout) else Layout.model_validate(layout_dict)
        template, cfg, geometry, _ = prepare(layout, cfg)
    else:
        template = get_template(cfg.template)
        cfg, _ = template.resolve_config(cfg)
    return simulate(geometry, cfg, template, seed)


# --------------------------------------------------------------------------------------------------------------
# worker processes
# --------------------------------------------------------------------------------------------------------------
_WORKER_GEOMETRY: SimGeometry | None = None


def _init_worker(geometry_blob: bytes) -> None:
    global _WORKER_GEOMETRY
    _WORKER_GEOMETRY = pickle.loads(geometry_blob)


def _run_in_worker(config_dict: dict[str, Any], seed: int) -> dict[str, Any]:
    assert _WORKER_GEOMETRY is not None, "worker not initialised"
    cfg = ScenarioConfig.model_validate(config_dict)
    return simulate(_WORKER_GEOMETRY, cfg, get_template(cfg.template), seed).model_dump()


def _report(progress: Progress | None, frac: float, msg: str) -> None:
    if progress is None:
        return
    try:
        progress(max(0.0, min(1.0, frac)), msg)
    except Exception:  # a broken progress callback must never break a simulation
        pass


def _run_seeds(geom: SimGeometry, cfg: ScenarioConfig, template: Template, seeds: list[int],
               workers: int | None, progress: Progress | None, notes: list[str]) -> tuple[list[RunResult], int]:
    """Run all seeds. ``workers=None`` is adaptive: the first seed runs here and the others go to a process pool
    only when they would take longer than starting the pool (small scenarios finish faster in-process)."""
    results: dict[int, RunResult] = {}
    n = len(seeds)

    def done(seed: int, res: RunResult) -> None:
        results[seed] = res
        _report(progress, 0.1 + 0.85 * len(results) / n, f"Seed {seed} done ({len(results)}/{n})")

    todo = list(seeds)
    if workers is None:
        done(todo[0], simulate(geom, cfg, template, todo[0]))
        todo = todo[1:]
        cpus = min(os.cpu_count() or 1, DEFAULT_MAX_WORKERS)
        workers = 1 if results[seeds[0]].elapsed_s * len(todo) < PARALLEL_MIN_WORK_S else cpus
    workers = max(1, min(int(workers), len(todo) or 1))
    used = 1
    if workers > 1 and len(todo) > 1:
        cfg_dict = cfg.model_dump(mode="json")
        try:
            ctx = multiprocessing.get_context("spawn")
            blob = pickle.dumps(geom, protocol=pickle.HIGHEST_PROTOCOL)
            with ProcessPoolExecutor(max_workers=workers, mp_context=ctx, initializer=_init_worker,
                                     initargs=(blob,)) as pool:
                futures = {pool.submit(_run_in_worker, cfg_dict, s): s for s in todo}
                for fut in as_completed(futures):
                    done(futures[fut], RunResult.model_validate(fut.result()))
            used = workers
        except (BrokenProcessPool, OSError, PermissionError, NotImplementedError, ImportError,
                pickle.PicklingError, EOFError) as exc:
            notes.append(f"Parallel workers were unavailable ({type(exc).__name__}); seeds ran one after another.")
    for s in todo:
        if s not in results:
            done(s, simulate(geom, cfg, template, s))
    return [results[s] for s in seeds], used


def run_scenario(layout: Layout, config: ScenarioConfig, seeds: list[int] | None = None,
                 progress: Progress | None = None, workers: int | None = None) -> SimulationResult:
    """Run a scenario over its seeds (default ``config.seed_list()``, 10 seeds) and aggregate into ranges.

    ``workers``: ``None`` (default) decides automatically — one seed runs here, the rest go to up to
    ``min(cpu count, 8)`` worker processes when that is faster; ``1`` runs everything in this process; ``k > 1``
    always uses ``k`` worker processes. Results are identical whichever way the seeds run.
    Raises :class:`ScenarioValidationError` when the layout or scenario cannot be simulated.
    """
    t0 = time.perf_counter()
    _report(progress, 0.0, "Checking the layout")
    template, cfg, geom, notes = prepare(layout, config)
    seed_list = list(dict.fromkeys(seeds)) if seeds is not None else cfg.seed_list()
    if not seed_list:
        raise ScenarioValidationError(["At least one seed is needed."])
    _report(progress, 0.1, f"Walking network ready ({geom.stats.get('nodes', 0)} places); running "
                           f"{len(seed_list)} seeds")
    runs, used = _run_seeds(geom, cfg, template, seed_list, workers, progress, notes)
    result = aggregate(template, cfg, geom, runs, notes=notes, elapsed_s=time.perf_counter() - t0, workers=used)
    _report(progress, 0.97, "Evacuation check")
    result.evacuation = crowd_check(geom, template.evacuation_occupants(result), engine=cfg.movement,
                                    layout=layout)
    result.elapsed_s = round(time.perf_counter() - t0, 3)
    _report(progress, 1.0, "Done")
    return result
