"""Engine: 10-seed ranges, parallel workers, determinism, timing (NFR) and guards."""
from __future__ import annotations

import json
import time

import pytest

from app.demo_layouts import cafe_layout
from app.sim import TEMPLATES, DemandProfile, ScenarioConfig, run_scenario
from app.sim.schemas import ENGINE_VERSION


def _cafe_cfg(**update) -> ScenarioConfig:
    cfg = TEMPLATES["cafe_service"].default_config()
    return cfg.model_copy(update=update) if update else cfg


@pytest.fixture(scope="module")
def ten_seeds():
    return run_scenario(cafe_layout(), _cafe_cfg(), workers=1)


def test_ten_seeds_aggregate_into_ranges(ten_seeds):
    res = ten_seeds
    assert res.seeds == list(range(1, 11)) and len(res.runs) == 10
    assert res.engine_version == ENGINE_VERSION
    for key, k in res.kpis.items():
        if k.n == 0:
            continue
        assert k.min <= k.p10 <= k.median <= k.p90 <= k.max, key
        assert k.min <= k.mean <= k.max, key
        assert k.unit and k.label
    assert res.kpis["avg_wait_min"].n == 10
    assert res.kpis["avg_wait_min"].higher_is_better is False
    assert res.kpis["throughput_per_h"].higher_is_better is True
    assert res.kpis["utilization_cashier"].higher_is_better is None
    per_seed = sorted(r.kpis["throughput_per_h"] for r in res.runs)
    assert res.kpis["throughput_per_h"].min == per_seed[0] and res.kpis["throughput_per_h"].max == per_seed[-1]
    assert len({r.kpis["throughput_per_h"] for r in res.runs}) > 1, "seeds must differ"


def test_time_series_bands_and_heatmap(ten_seeds):
    res = ten_seeds
    band = res.timeseries["queue_length"]
    assert len(band.minutes) == len(band.median) == len(band.p10) == len(band.p90) == 180
    assert band.clock[0] == "07:00" and band.clock[60] == "08:00"
    assert all(lo <= mid <= hi for lo, mid, hi in zip(band.p10, band.median, band.p90))
    occupancy = res.timeseries["occupancy"].median
    assert max(occupancy[60:120]) > max(occupancy[:15]), "the rush hour is busier than opening time"
    hm = res.heatmap
    assert hm is not None and hm.cell == 0.5 and len(hm.values) == hm.cols * hm.rows
    assert hm.max == pytest.approx(max(hm.values))
    for h in res.hotspots:
        assert h.los in "ABCDEF" and h.kind in ("walkway", "standing")
        assert h.p10 <= h.p90 and 0 <= h.seeds_congested <= 10
        assert h.clock is not None and h.near
    size = len(json.dumps(res.model_dump(mode="json")))
    assert size < 500_000


def test_parallel_and_sequential_give_identical_runs():
    cfg = _cafe_cfg(duration_min=90)
    seq = run_scenario(cafe_layout(), cfg, seeds=[1, 2, 3], workers=1)
    par = run_scenario(cafe_layout(), cfg, seeds=[1, 2, 3], workers=3)
    assert [r.kpis for r in seq.runs] == [r.kpis for r in par.runs]
    assert seq.kpis == par.kpis
    assert seq.heatmap == par.heatmap


def test_three_hour_cafe_ten_seeds_within_two_minutes():
    """NFR: a 3-hour scenario with 10 seeds in parallel finishes within 2 minutes."""
    cfg = _cafe_cfg()
    assert cfg.duration_min == 180 and cfg.seeds == 10
    t0 = time.perf_counter()
    res = run_scenario(cafe_layout(), cfg, workers=8)
    elapsed = time.perf_counter() - t0
    print(f"\n3-hour café, 10 seeds, {res.workers} worker process(es): {elapsed:.1f} s "
          f"(per seed {sum(r.elapsed_s for r in res.runs) / 10:.3f} s)")
    assert elapsed < 120.0
    assert res.kpis["throughput_per_h"].n == 10
    t1 = time.perf_counter()
    auto = run_scenario(cafe_layout(), cfg)
    print(f"3-hour café, 10 seeds, automatic worker choice ({auto.workers}): {time.perf_counter() - t1:.1f} s")
    assert [r.kpis for r in auto.runs] == [r.kpis for r in res.runs]


def test_progress_callback_reports_monotonic_fractions():
    calls: list[tuple[float, str]] = []
    run_scenario(cafe_layout(), _cafe_cfg(duration_min=60), seeds=[1, 2], workers=1,
                 progress=lambda f, m: calls.append((f, m)))
    fractions = [f for f, _ in calls]
    assert fractions[0] == 0.0 and fractions[-1] == 1.0
    assert fractions == sorted(fractions)
    assert any("Seed" in m for _, m in calls)


def test_broken_progress_callback_is_ignored():
    def boom(frac: float, msg: str) -> None:
        raise RuntimeError("UI went away")

    res = run_scenario(cafe_layout(), _cafe_cfg(duration_min=30), seeds=[1], workers=1, progress=boom)
    assert res.kpis["arrivals"].n == 1


def test_runaway_runs_are_stopped():
    busy = DemandProfile.rate_table([(0, 180, 600)], start_time="07:00")
    res = run_scenario(cafe_layout(), _cafe_cfg(demand=busy, max_events=1000), seeds=[1], workers=1)
    assert res.runs[0].truncated and res.runs[0].events == 1000
    assert any("max_events" in w for w in res.warnings)


def test_warmup_excludes_early_arrivals():
    full = run_scenario(cafe_layout(), _cafe_cfg(duration_min=120), seeds=[4], workers=1)
    warm = run_scenario(cafe_layout(), _cafe_cfg(duration_min=120, warmup_min=30), seeds=[4], workers=1)
    assert warm.kpis["arrivals"].median < full.kpis["arrivals"].median
    assert len(warm.timeseries["occupancy"].median) == 120  # charts still cover the whole scenario
    assert any("warm-up" in line for line in warm.assumptions)


def test_duplicate_seeds_run_once():
    res = run_scenario(cafe_layout(), _cafe_cfg(duration_min=30), seeds=[5, 5, 6], workers=1)
    assert res.seeds == [5, 6]
