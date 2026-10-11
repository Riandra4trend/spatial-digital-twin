"""Distributions, demand profiles (rate table, window, history replay) and PRD 1 history import."""
from __future__ import annotations

from datetime import datetime, timedelta
from statistics import mean

import numpy as np
import pytest
from pydantic import ValidationError

from app.sim.demand import cluster_groups, generate_arrivals, history_profile, profile_from_history
from app.sim.schemas import DemandProfile, Distribution, ScenarioConfig, Staffing, clock_label


# -- distributions ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kwargs", [
    {"kind": "uniform", "low": 5},                                  # missing high
    {"kind": "uniform", "low": 5, "high": 2},                       # low > high
    {"kind": "triangular", "low": 1, "mode": 5, "high": 3},         # mode outside
    {"kind": "exponential", "mean": 0},                             # mean must be > 0
    {"kind": "fixed", "value": 1, "mean": 2},                       # parameter of another kind
    {"kind": "normal", "mean": -1, "sd": 1},                        # negative mean
    {"kind": "lognormal", "mean": 10},                              # missing sd
    {"kind": "gamma", "mean": 1},                                   # unknown kind
])
def test_distribution_validation(kwargs):
    with pytest.raises(ValidationError):
        Distribution(**kwargs)


@pytest.mark.parametrize("dist", [
    Distribution.fixed(3.0),
    Distribution.exponential(10.0),
    Distribution.normal(20.0, 4.0),
    Distribution.lognormal(35.0, 15.0, "min"),
    Distribution.triangular(5.0, 10.0, 15.0, "min"),
    Distribution.triangular(2.0, 2.0, 9.0),
    Distribution.uniform(45.0, 90.0),
])
def test_distribution_sample_mean_matches(dist):
    rng = np.random.default_rng(0)
    xs = [dist.sample(rng) for _ in range(20_000)]
    assert min(xs) >= 0.0
    assert mean(xs) == pytest.approx(dist.mean_value(), rel=0.03)


def test_distribution_clamping_cap_and_units():
    rng = np.random.default_rng(1)
    wide = Distribution.normal(1.0, 5.0)
    assert min(wide.sample(rng) for _ in range(2000)) >= 0.0
    capped = Distribution.lognormal(35, 30, "min", cap=60)
    assert max(capped.sample(rng) for _ in range(2000)) <= 60.0
    assert Distribution.fixed(2, "min").sample_seconds(rng) == 120.0
    assert Distribution.uniform(2, 4, "min").mean_seconds() == pytest.approx(180.0)
    with pytest.raises(ValueError):
        Distribution.fixed(3, "count").sample_seconds(rng)
    assert Distribution.lognormal(8, 6, "count").sample_count(rng) >= 1
    assert "45–90 s" in Distribution.uniform(45, 90).describe()
    assert Distribution.uniform(45, 90).scaled(2.0).mean_value() == pytest.approx(135.0)


def test_degenerate_distributions_keep_draw_count():
    """Changing a parameter must not shift later random draws (common random numbers)."""
    a, b = np.random.default_rng(5), np.random.default_rng(5)
    Distribution.triangular(3, 3, 3).sample(a)
    Distribution.triangular(1, 3, 9).sample(b)
    assert a.random() == b.random()


# -- demand profiles --------------------------------------------------------------------------------------------
def test_window_300_guests_exact_head_count():
    profile = DemandProfile.window(300, 0, 60, "normal", group_size={1: 0.25, 2: 0.5, 3: 0.1, 4: 0.15})
    for seed in range(6):
        arrivals = generate_arrivals(profile, 120, np.random.default_rng(seed))
        assert sum(a.size for a in arrivals) == 300
        assert all(0.0 <= a.t_s <= 3600.0 for a in arrivals)
        assert [a.t_s for a in arrivals] == sorted(a.t_s for a in arrivals)
        assert 300 / 4 <= len(arrivals) <= 300
        mid = [a for a in arrivals if 900 <= a.t_s <= 2700]
        assert sum(a.size for a in mid) > 0.6 * 300  # a bell around the middle of the window


def test_window_last_group_is_trimmed():
    profile = DemandProfile.window(7, 0, 10, group_size={4: 1.0})
    arrivals = generate_arrivals(profile, 30, np.random.default_rng(0))
    assert [a.size for a in arrivals] == [4, 3]


def test_window_shapes():
    def avg_time(shape: str) -> float:
        p = DemandProfile.window(400, 0, 60, shape, group_size={1: 1.0})
        return mean(a.t_s for a in generate_arrivals(p, 60, np.random.default_rng(3)))

    assert avg_time("front_loaded") < avg_time("uniform") < avg_time("back_loaded")
    assert avg_time("normal") == pytest.approx(1800, rel=0.05)


def test_rate_table_counts_people_and_groups():
    profile = DemandProfile.rate_table([(0, 60, 120)], group_size={2: 1.0})
    people = [sum(a.size for a in generate_arrivals(profile, 60, np.random.default_rng(s))) for s in range(60)]
    assert mean(people) == pytest.approx(120, rel=0.05)
    assert profile.expected_people(60) == pytest.approx(120)
    assert profile.expected_people(30) == pytest.approx(60)
    piecewise = DemandProfile.rate_table([(0, 30, 0), (30, 60, 240)], group_size={1: 1.0})
    arrivals = generate_arrivals(piecewise, 60, np.random.default_rng(1))
    assert arrivals and all(a.t_s >= 1800 for a in arrivals)


def test_rate_table_rejects_overlaps():
    with pytest.raises(ValidationError):
        DemandProfile.rate_table([(0, 60, 10), (30, 90, 10)])


def test_history_replay_is_exact_and_seed_independent():
    profile = DemandProfile.history([0.0, 0.02, 0.05, 1.0, 5.0, 500.0], start_time="18:00")
    runs = [generate_arrivals(profile, 120, np.random.default_rng(s)) for s in range(3)]
    assert runs[0] == runs[1] == runs[2]
    assert [(a.t_s, a.size) for a in runs[0]] == [(0.0, 3), (60.0, 1), (300.0, 1)]  # 500 min is after the end
    grouped = DemandProfile.history([1.0, 2.0, 3.0], history_unit="group", group_size={2: 1.0})
    assert [a.size for a in generate_arrivals(grouped, 10, np.random.default_rng(0))] == [2, 2, 2]


def test_cluster_groups_caps_group_size():
    times = [0.0 + 1.0 * k for k in range(20)]
    assert [n for _, n in cluster_groups(times, 4.0)] == [8, 8, 4]


def test_profile_from_history_rates_and_groups():
    base = datetime(2026, 9, 1, 7, 3)
    ts = [base + timedelta(minutes=k * 0.4) for k in range(30)]                     # 30 in 07:03–07:15
    ts += [datetime(2026, 9, 1, 7, 15) + timedelta(seconds=15 * k) for k in range(60)]  # 60 in 07:15–07:30
    ts += [datetime(2026, 9, 1, 7, 40) + timedelta(seconds=s) for s in (0, 2, 4)]     # one group of 3
    p = profile_from_history(ts, bucket_min=15)
    assert p.mode == "rate_table" and p.start_time == "07:00"
    rates = [(s.start_min, s.end_min, s.rate_per_h) for s in p.segments]
    assert rates[0] == (0, 15, 120.0)
    assert rates[1] == (15, 30, 240.0)
    assert rates[2] == (30, 45, 12.0)
    assert p.expected_people(45) == pytest.approx(93)
    assert 3 in p.group_size
    assert clock_label(p.start_time, 90) == "08:30"


def test_profile_from_history_folds_several_days():
    ts = []
    for day in range(3):
        start = datetime(2026, 9, 7 + day, 12, 0)
        ts += [start + timedelta(minutes=2 * k) for k in range(30)]   # 30 people per hour each day
    p = profile_from_history(ts, bucket_min=60, group_gap_s=None)
    assert p.start_time == "12:00"
    assert [s.rate_per_h for s in p.segments] == [30.0]
    assert p.group_size == {1: 1.0}


def test_history_profile_replay_builder():
    ts = [datetime(2026, 9, 1, 18, 30, 10), datetime(2026, 9, 1, 18, 31, 0)]
    p = history_profile(ts)
    assert p.mode == "history" and p.start_time == "18:30"
    assert p.arrivals_min == pytest.approx([1 / 6, 1.0])


def test_profile_json_roundtrip_and_staffing():
    profile = DemandProfile.window(300, 0, 60, "front_loaded", start_time="18:30")
    again = DemandProfile.model_validate(profile.model_dump(mode="json"))
    assert again == profile
    staff = Staffing.model_validate({"cashier": 2})
    assert staff.counts == {"cashier": 2}
    shifts = Staffing(counts={"cashier": 1}, shifts=[
        {"role": "cashier", "start_min": 0, "end_min": 60, "count": 1},
        {"role": "cashier", "start_min": 60, "end_min": 180, "count": 2},
        {"role": "cashier", "start_min": 90, "end_min": 120, "count": 1},
    ])
    assert shifts.schedule("cashier", 180) == [(0.0, 60.0, 1), (60.0, 90.0, 2), (90.0, 120.0, 3), (120.0, 180.0, 2)]
    assert shifts.count_at("cashier", 100) == 3
    assert shifts.max_count("cashier", 180) == 3
    assert shifts.schedule("barista", 180) == [(0.0, 180.0, 0)]
    with pytest.raises(ValidationError):
        ScenarioConfig(template="cafe_service", demand=profile, duration_min=60, warmup_min=60)
