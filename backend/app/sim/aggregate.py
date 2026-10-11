"""Seeds → ranges (DT-FR-64): KPI ranges, per-minute bands, and hotspots/heatmap aggregated over seeds.

* A KPI's range is reported as min / p10 / median / mean / p90 / max over the seeds; show p10–p90 as "likely range".
* Per-minute series: median and p10–p90 band per minute.
* Heatmap: per cell, the median over seeds of each seed's peak 1-minute density (a typical busy minute, not the
  single worst seed). Hotspots are found on that map; each carries its own p10–p90 over seeds and how many seeds
  were congested (LOS D or worse) there.
"""
from __future__ import annotations

import math
from collections import Counter
from typing import TYPE_CHECKING

import numpy as np

from .crowd import congestion_threshold, find_hotspots
from .geometry import SimGeometry
from .schemas import (
    Heatmap, Hotspot, KpiRange, RunResult, RunSummary, ScenarioConfig, SeriesBand, SimulationResult, clock_label,
)

if TYPE_CHECKING:
    from .templates.base import KpiSpec, Template


def _r(v: float, nd: int = 4) -> float:
    return round(float(v), nd)


def kpi_range(values: list[float | None], spec: KpiSpec) -> KpiRange:
    vals = [float(v) for v in values if v is not None and math.isfinite(v)]
    base = dict(label=spec.label, unit=spec.unit, higher_is_better=spec.higher_is_better,
                description=spec.description, n=len(vals))
    if not vals:
        return KpiRange(**base)
    arr = np.asarray(vals)
    p10, med, p90 = np.percentile(arr, [10, 50, 90])
    return KpiRange(**base, min=_r(arr.min()), p10=_r(p10), median=_r(med), mean=_r(arr.mean()), p90=_r(p90),
                    max=_r(arr.max()))


def series_band(arrays: list[list[float]], label: str, unit: str, start_time: str) -> SeriesBand | None:
    if not arrays:
        return None
    n = min(len(a) for a in arrays)
    if n == 0:
        return None
    m = np.asarray([a[:n] for a in arrays], dtype=float)
    p10, med, p90 = np.percentile(m, [10, 50, 90], axis=0)
    return SeriesBand(label=label, unit=unit, minutes=list(range(n)),
                      clock=[clock_label(start_time, k) for k in range(n)],
                      median=[_r(v, 3) for v in med], p10=[_r(v, 3) for v in p10], p90=[_r(v, 3) for v in p90])


def aggregate_crowd(runs: list[RunResult], geom: SimGeometry, start_time: str) -> tuple[Heatmap | None,
                                                                                        list[Hotspot]]:
    maps = [r for r in runs if r.heatmap is not None]
    if not maps:
        return None, []
    peaks = np.asarray([r.heatmap.values for r in maps], dtype=float)  # type: ignore[union-attr]
    minutes = np.asarray([r.heatmap.peak_minute or [0] * peaks.shape[1] for r in maps], dtype=float)  # type: ignore[union-attr]
    congested = np.asarray([r.congested_minutes or [0.0] * peaks.shape[1] for r in maps], dtype=float)
    votes = np.asarray([r.heatmap.standing or [0] * peaks.shape[1] for r in maps], dtype=float)  # type: ignore[union-attr]
    standing = votes.mean(axis=0) > 0.5
    med = np.median(peaks, axis=0)
    g = geom.density
    heatmap = Heatmap(origin=g.origin, cell=g.cell, cols=g.cols, rows=g.rows, values=[_r(v, 3) for v in med],
                      max=_r(med.max() if med.size else 0.0, 3), standing=[int(b) for b in standing.tolist()])
    hotspots: list[Hotspot] = []
    for h in find_hotspots(med, standing, g, landmarks=geom.landmarks):
        cell = h["cell"]
        col = peaks[:, cell]
        p10, p90 = np.percentile(col, [10, 90])
        thr = congestion_threshold(h["kind"] == "standing")
        minute = int(round(float(np.median(minutes[:, cell]))))
        hotspots.append(Hotspot(
            x=h["x"], y=h["y"], peak_density=h["peak_density"], los=h["los"], kind=h["kind"], near=h["near"],
            minute=minute, clock=clock_label(start_time, minute),
            congested_minutes=_r(float(np.median(congested[:, cell])), 1),
            p10=_r(p10, 3), p90=_r(p90, 3), seeds_congested=int((col >= thr).sum())))
    return heatmap, hotspots


def merge_warnings(runs: list[RunResult], extra: list[str]) -> list[str]:
    """Run warnings with how many seeds raised them, after the scenario-level ones."""
    out = list(dict.fromkeys(extra))
    counts: Counter[str] = Counter()
    order: list[str] = []
    for r in runs:
        for w in dict.fromkeys(r.warnings):
            if w not in counts:
                order.append(w)
            counts[w] += 1
    n = len(runs)
    for w in order:
        out.append(w if counts[w] == n else f"{w} (in {counts[w]} of {n} seeds)")
    return out


def aggregate(template: Template, cfg: ScenarioConfig, geom: SimGeometry, runs: list[RunResult], *,
              notes: list[str], elapsed_s: float, workers: int) -> SimulationResult:
    runs = sorted(runs, key=lambda r: r.seed)
    specs = template.kpi_specs(cfg)
    kpis = {name: kpi_range([r.kpis.get(name) for r in runs], spec) for name, spec in specs.items()}
    start = cfg.demand.start_time
    timeseries: dict[str, SeriesBand] = {}
    for key, (label, unit) in template.series_specs(cfg).items():
        band = series_band([r.series[key] for r in runs if key in r.series], label, unit, start)
        if band is not None:
            timeseries[key] = band
    heatmap, hotspots = aggregate_crowd(runs, geom, start)
    result = SimulationResult(
        template=template.id, template_name=template.name, scenario_name=cfg.name, level_id=geom.level_id,
        seeds=[r.seed for r in runs], duration_min=cfg.duration_min, warmup_min=cfg.warmup_min, start_time=start,
        kpis=kpis, timeseries=timeseries, hotspots=hotspots, heatmap=heatmap,
        runs=[RunSummary(seed=r.seed, kpis=r.kpis, events=r.events, truncated=r.truncated,
                         elapsed_s=r.elapsed_s) for r in runs],
        assumptions=template.assumptions(cfg), geometry=geom.summary(), config=cfg, workers=workers,
        elapsed_s=round(elapsed_s, 3),
    )
    result.warnings = merge_warnings(runs, list(geom.warnings) + list(notes) + template.result_warnings(result))
    return result
