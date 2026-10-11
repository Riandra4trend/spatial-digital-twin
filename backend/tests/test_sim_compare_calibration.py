"""Monotonic sanity checks, scenario comparison and calibration against observed data."""
from __future__ import annotations

import pytest

from app.demo_layouts import cafe_layout, warehouse_layout
from app.sim import (
    TEMPLATES, DemandProfile, Distribution, ObservedMetrics, ScenarioConfig, calibrate, compare, run_scenario,
)
from app.sim.calibration import target_utilization

SEEDS = [1, 2, 3, 4, 5, 6]


def _cafe(**params) -> ScenarioConfig:
    cfg = TEMPLATES["cafe_service"].default_config()
    return cfg.model_copy(update={"params": {**cfg.params, **params}})


def _staff(cfg: ScenarioConfig, **counts) -> ScenarioConfig:
    return cfg.model_copy(update={"staffing": cfg.staffing.model_copy(update={"counts": {**cfg.staffing.counts,
                                                                                         **counts}})})


@pytest.fixture(scope="module")
def cashier_pair():
    """A busy counter: 70 people/h for two hours, half of them take away."""
    cfg = _cafe(takeaway_share=0.5).model_copy(update={
        "duration_min": 120, "demand": DemandProfile.rate_table([(0, 120, 70)], start_time="08:00")})
    one = run_scenario(cafe_layout(), _staff(cfg, cashier=1), seeds=SEEDS, workers=1)
    two = run_scenario(cafe_layout(), _staff(cfg, cashier=2), seeds=SEEDS, workers=1)
    return one, two


def test_more_cashiers_lower_the_wait(cashier_pair):
    one, two = cashier_pair
    assert two.kpis["avg_wait_min"].median < one.kpis["avg_wait_min"].median
    assert two.kpis["avg_queue_len"].median < one.kpis["avg_queue_len"].median
    assert two.kpis["utilization_cashier"].median < one.kpis["utilization_cashier"].median
    # common random numbers: every seed is better or equal, not only the median
    for a, b in zip(one.runs, two.runs):
        assert b.kpis["avg_wait_min"] <= a.kpis["avg_wait_min"] + 1e-9


def test_more_tables_mean_fewer_lost_customers_when_seats_are_the_bottleneck():
    cfg = _cafe(takeaway_share=0.0).model_copy(update={
        "duration_min": 120, "demand": DemandProfile.rate_table([(0, 120, 45)], start_time="12:00"),
        "service": {"dwell": Distribution.lognormal(45, 15, "min")}})
    full = cafe_layout()
    half = cafe_layout()
    tables = [o for o in half.objects if o.category == "table"]
    half.objects = [o for o in half.objects if o not in tables[:4]]
    few = run_scenario(half, cfg, seeds=SEEDS, workers=1)
    many = run_scenario(full, cfg, seeds=SEEDS, workers=1)
    assert few.geometry["seats"] == 16 and many.geometry["seats"] == 32
    assert many.kpis["lost_no_seat"].median < few.kpis["lost_no_seat"].median
    assert many.kpis["lost_pct"].median < few.kpis["lost_pct"].median
    assert many.kpis["peak_seated"].median > few.kpis["peak_seated"].median
    assert any("Seats are the bottleneck" in w for w in few.warnings)


# -- compare --------------------------------------------------------------------------------------------------------
def test_compare_with_itself_finds_no_difference(cashier_pair):
    one, _ = cashier_pair
    c = compare(one, one)
    assert all(r["direction"] in ("same", "n/a") for r in c["kpis"].values())
    assert not c["summary"]["significant_better"] and not c["summary"]["significant_worse"]
    assert "No KPI differs" in c["headline"][0]
    assert not c["notes"]


def test_compare_direction_and_significance(cashier_pair):
    one, two = cashier_pair
    c = compare(one, two)
    wait = c["kpis"]["avg_wait_min"]
    assert wait["direction"] == "better" and wait["significant"]
    assert wait["delta"] < 0 and wait["delta_pct"] < -50
    assert c["kpis"]["utilization_cashier"]["direction"] == "changed"
    assert "avg_wait_min" in c["summary"]["significant_better"]
    assert any("wait" in line.lower() for line in c["headline"])
    back = compare(two, one)
    assert back["kpis"]["avg_wait_min"]["direction"] == "worse"


def test_compare_notes_different_seeds_and_demand(cashier_pair):
    one, _ = cashier_pair
    other = run_scenario(cafe_layout(), _cafe().model_copy(update={"duration_min": 120}), seeds=[7, 8], workers=1)
    notes = " ".join(compare(one, other)["notes"])
    assert "different seeds" in notes and "demand" in notes


# -- calibration ----------------------------------------------------------------------------------------------------
def test_calibration_passes_when_observations_match(cashier_pair):
    one, _ = cashier_pair
    k = one.kpis
    obs = ObservedMetrics(avg_queue_length=k["avg_queue_len"].median, avg_wait_min=k["avg_wait_min"].median,
                          avg_dwell_min=k["avg_dwell_min"].median, throughput_per_h=k["throughput_per_h"].median,
                          peak_occupancy=k["peak_occupancy"].median)
    report = calibrate(one, obs)
    assert report["status"] == "pass" and report["passed"]
    assert all(abs(r["error_pct"]) < 1e-6 for r in report["metrics"])
    assert not report["suggestions"]


def test_calibration_fails_with_concrete_suggestions(cashier_pair):
    one, _ = cashier_pair
    sim_queue = one.kpis["avg_queue_len"].median
    sim_dwell = one.kpis["avg_dwell_min"].median
    report = calibrate(one, ObservedMetrics(avg_queue_length=sim_queue * 2.5, avg_dwell_min=sim_dwell + 12))
    assert report["status"] == "fail"
    rows = {r["metric"]: r for r in report["metrics"]}
    assert rows["avg_queue_length"]["error_pct"] == pytest.approx(-60.0, abs=0.1)
    queue_hint = rows["avg_queue_length"]["suggestions"][0]
    assert "'order' time by ×1." in queue_hint and "busy about" in queue_hint
    dwell_hint = rows["avg_dwell_min"]["suggestions"][0]
    assert "dwell mean to about" in dwell_hint
    assert report["suggestions"] and "re-run" in report["summary"]


def test_calibration_needs_queue_or_dwell(cashier_pair):
    one, _ = cashier_pair
    report = calibrate(one, ObservedMetrics(throughput_per_h=10.0))
    assert report["status"] == "insufficient_data" and not report["passed"]
    assert report["metrics"][0]["status"] == "fail"
    assert "demand" in report["metrics"][0]["suggestions"][0]


def test_calibration_maps_warehouse_cycle_time():
    cfg = TEMPLATES["warehouse_picking"].default_config().model_copy(update={"duration_min": 90})
    res = run_scenario(warehouse_layout(), cfg, seeds=[1, 2], workers=1)
    cycle = res.kpis["cycle_time_avg_min"].median
    report = calibrate(res, ObservedMetrics(avg_dwell_min=cycle))
    assert report["status"] == "pass"
    assert report["metrics"][0]["kpi"] == "cycle_time_avg_min"


def test_target_utilization_math():
    # a longer observed queue needs a busier server, a shorter one a less busy server
    assert target_utilization(0.6, 1, 2.0) > 0.6 > target_utilization(0.6, 1, 0.5)
    assert target_utilization(0.6, 1, 1.0) == pytest.approx(0.6, abs=1e-6)
    # M/M/1: Lq = rho^2 / (1 - rho); at rho = 0.5 Lq = 0.5, and Lq = 2.0 needs rho = sqrt(3) - 1
    assert target_utilization(0.5, 1, 4.0) == pytest.approx(3 ** 0.5 - 1, abs=1e-6)
