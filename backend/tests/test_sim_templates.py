"""Each template on the demo layouts, determinism, validation messages and template options."""
from __future__ import annotations

import json

import pytest

from app.demo_layouts import cafe_layout, event_layout, office_layout, retail_layout, warehouse_layout
from app.schemas.layout import Layout
from app.sim import (
    TEMPLATES, DemandProfile, ScenarioConfig, ScenarioValidationError, SimulationResult, run_scenario, run_single,
    templates_for,
)
from app.sim.engine import prepare, simulate

DEMO = {"cafe_service": cafe_layout, "retail_checkout": retail_layout, "event_arrival": event_layout,
        "warehouse_picking": warehouse_layout}
SEEDS = [1, 2, 3]


def _cfg(template_id: str, **update) -> ScenarioConfig:
    cfg = TEMPLATES[template_id].default_config()
    return cfg.model_copy(update=update) if update else cfg


def _with_params(cfg: ScenarioConfig, **params) -> ScenarioConfig:
    return cfg.model_copy(update={"params": {**cfg.params, **params}})


@pytest.fixture(scope="module")
def demo_results() -> dict[str, SimulationResult]:
    return {tid: run_scenario(make(), _cfg(tid), seeds=SEEDS, workers=1) for tid, make in DEMO.items()}


def test_registry_and_catalogue():
    assert set(TEMPLATES) == set(DEMO)
    for t in TEMPLATES.values():
        info = t.describe()
        json.dumps(info)  # the API can serve it as is
        assert info["assumptions"] and info["kpis"] and info["service"]
        cfg = t.default_config()
        assert ScenarioConfig.model_validate(cfg.model_dump(mode="json")) == cfg
        assert t.resolve_config(cfg)[0] == cfg
    assert [t.id for t in templates_for("cafe")] == ["cafe_service"]
    assert len(templates_for("other")) == 4


@pytest.mark.parametrize("template_id", list(DEMO))
def test_template_runs_on_demo_layout(demo_results, template_id):
    res = demo_results[template_id]
    assert res.template == template_id and res.seeds == SEEDS and len(res.runs) == 3
    assert res.kpis["throughput_per_h"].n == 3 and res.kpis["throughput_per_h"].median > 0
    for key, k in res.kpis.items():
        if k.n:
            assert k.min <= k.p10 <= k.median <= k.p90 <= k.max, key
    assert set(res.timeseries) >= {"queue_length", "occupancy", "crowd_density"}
    assert len(res.timeseries["occupancy"].median) == int(res.duration_min)
    assert res.heatmap is not None and len(res.heatmap.values) == res.heatmap.cols * res.heatmap.rows
    assert res.assumptions and res.evacuation and res.evacuation["evacuation_s"] is not None
    again = SimulationResult.model_validate(json.loads(json.dumps(res.model_dump(mode="json"))))
    assert again.kpis == res.kpis


def test_cafe_kpis_are_plausible(demo_results):
    k = demo_results["cafe_service"].kpis
    assert 25 < k["throughput_per_h"].median < 55  # about 42 people/h arrive on average
    assert 0 <= k["avg_wait_min"].median < 5
    assert 0 < k["utilization_cashier"].median < 100 and 0 < k["utilization_barista"].median < 100
    assert 0 <= k["lost_pct"].median < 40
    assert k["peak_seated"].max <= 32  # never more people seated than seats
    assert 2 < k["order_ready_wait_min"].median < 6  # preparation takes 2–4 min


def test_retail_kpis_are_plausible(demo_results):
    k = demo_results["retail_checkout"].kpis
    assert k["transactions_per_h"].median > 50
    assert 0 < k["self_checkout_share_pct"].median < 100
    assert 5 < k["avg_basket_items"].median < 12
    assert k["walk_m_per_customer"].median > 10


def test_event_kpis_are_plausible(demo_results):
    k = demo_results["event_arrival"].kpis
    assert k["seated_guests"].median == 200 and k["unseated_guests"].median == 100  # 300 guests, 200 seats
    assert k["peak_occupancy"].median == 300
    assert k["time_to_50pct_seated_min"].median < k["time_to_target_seated_min"].median <= 120
    assert any("200 seats" in w for w in demo_results["event_arrival"].warnings)


def test_warehouse_kpis_are_plausible(demo_results):
    k = demo_results["warehouse_picking"].kpis
    assert 40 < k["throughput_per_h"].median < 75  # 60 orders/h arrive
    assert 20 < k["walk_m_per_order"].median < 200
    assert 0 < k["utilization_picker"].median < 100 and 0 < k["utilization_packer"].median < 100
    assert k["cycle_time_avg_min"].median > 1


def test_run_single_is_deterministic_per_seed():
    lay, cfg = cafe_layout().model_dump(), _cfg("cafe_service").model_dump()
    a, b = run_single(lay, cfg, 7), run_single(lay, cfg, 7)
    assert a.model_dump(exclude={"elapsed_s"}) == b.model_dump(exclude={"elapsed_s"})
    c = run_single(lay, cfg, 8)
    assert c.kpis != a.kpis


def test_same_customers_across_options_common_random_numbers():
    """Changing staffing must not change who arrives (same seed → same demand)."""
    template, cfg, geom, _ = prepare(cafe_layout(), _cfg("cafe_service"))
    more = cfg.model_copy(update={"staffing": cfg.staffing.model_copy(update={"counts": {**cfg.staffing.counts,
                                                                                          "cashier": 2}})})
    _, more, _, _ = prepare(cafe_layout(), more)
    a, b = simulate(geom, cfg, template, 3), simulate(geom, more, template, 3)
    assert a.kpis["arrivals"] == b.kpis["arrivals"]


# -- validation --------------------------------------------------------------------------------------------------
def test_cafe_without_counters_gives_a_clear_message():
    lay = cafe_layout()
    lay.objects = [o for o in lay.objects if o.category != "counter"]
    lay.key_points = [k for k in lay.key_points if k.kind != "counter"]
    t = TEMPLATES["cafe_service"]
    problems = t.validate_layout(lay)
    assert problems and problems[0].startswith("Café service needs a counter or cashier (service point) and seats")
    with pytest.raises(ScenarioValidationError) as err:
        run_scenario(lay, t.default_config(), seeds=[1], workers=1)
    assert any("counter or cashier" in p for p in err.value.problems)


def test_cafe_without_seats_or_counters():
    lay = cafe_layout()
    lay.objects = [o for o in lay.objects if o.category not in ("counter", "table")]
    lay.key_points = [k for k in lay.key_points if k.kind != "counter"]
    assert "no counter, cashier or seats" in TEMPLATES["cafe_service"].validate_layout(lay)[0]


@pytest.mark.parametrize("template_id, strip, phrase", [
    ("retail_checkout", ("checkout",), "needs at least one checkout"),
    ("warehouse_picking", ("rack", "shelf"), "needs racks or shelving"),
    ("warehouse_picking", ("counter",), "needs a packing station"),
    ("event_arrival", ("table",), "needs tables or seats"),
])
def test_validation_messages(template_id, strip, phrase):
    lay = DEMO[template_id]()
    lay.objects = [o for o in lay.objects if o.category not in strip]
    # key points can stand in for service points, so remove those of the same kind too
    lay.key_points = [k for k in lay.key_points if k.kind not in ("checkout", "packing", "dock")]
    lay.zones = [z for z in lay.zones if z.kind != "packing"]
    problems = TEMPLATES[template_id].validate_layout(lay)
    assert any(phrase in p for p in problems), problems


def test_key_point_can_stand_in_for_a_missing_checkout():
    lay = retail_layout()
    lay.objects = [o for o in lay.objects if o.category != "checkout"]
    res = run_scenario(lay, _cfg("retail_checkout"), seeds=[1], workers=1)
    assert any("key point is used as a single checkout" in w for w in res.warnings)
    assert res.kpis["transactions_per_h"].median > 0


def test_layout_without_entrance():
    lay = cafe_layout()
    lay.openings = [o for o in lay.openings if o.kind == "window"]
    lay.key_points = [k for k in lay.key_points if k.kind != "entrance"]
    assert any("No entrance" in p for p in TEMPLATES["cafe_service"].validate_layout(lay))


def test_office_layout_is_rejected_for_cafe_service():
    with pytest.raises(ScenarioValidationError) as err:
        run_scenario(office_layout(), _cfg("cafe_service"), seeds=[1], workers=1)
    assert "counter or cashier" in str(err.value)


@pytest.mark.parametrize("update, phrase", [
    ({"service": {"ordr": {"kind": "fixed", "value": 30}}}, "Unknown service time"),
    ({"params": {"takeaway_share": 2}}, "params.takeaway_share"),
    ({"params": {"no_such_knob": 1}}, "params.no_such_knob"),
    ({"staffing": {"cashier": 0}}, "at least one cashier"),
    ({"template": "spaceship"}, "Unknown template"),
])
def test_config_errors(update, phrase):
    data = {**_cfg("cafe_service").model_dump(mode="json"), **update}
    with pytest.raises(ScenarioValidationError) as err:
        run_scenario(cafe_layout(), ScenarioConfig.model_validate(data), seeds=[1], workers=1)
    assert phrase in str(err.value)


def test_unknown_level_is_rejected():
    with pytest.raises(ScenarioValidationError):
        run_scenario(cafe_layout(), _cfg("cafe_service", level_id="L9"), seeds=[1], workers=1)


# -- template options --------------------------------------------------------------------------------------------
def test_cafe_table_service_reports_waiter_walking():
    cfg = _with_params(_cfg("cafe_service"), service_mode="table", wait_for_table_min=5)
    cfg = cfg.model_copy(update={"staffing": cfg.staffing.model_copy(update={"counts": {"cashier": 1, "barista": 2,
                                                                                         "waiter": 2}})})
    res = run_scenario(cafe_layout(), cfg, seeds=[1, 2], workers=1)
    k = res.kpis
    assert k["staff_walk_m_per_h"].median > 100
    assert 5 < k["staff_walk_m_per_order"].median < 80
    assert 0 < k["utilization_waiter"].median < 100
    assert any("waiter" in line for line in res.assumptions)


def test_cafe_shifts_change_capacity():
    base = _cfg("cafe_service")
    shifts = base.model_copy(update={"staffing": {"counts": {"barista": 2}, "shifts": [
        {"role": "cashier", "start_min": 0, "end_min": 60, "count": 1},
        {"role": "cashier", "start_min": 60, "end_min": 180, "count": 2}]}})
    res = run_scenario(cafe_layout(), shifts, seeds=[1, 2], workers=1)
    assert res.kpis["utilization_cashier"].median > 0
    assert any("cashier" in line and "60–180" in line for line in res.assumptions)


def test_retail_single_snake_queue():
    res = run_scenario(retail_layout(), _with_params(_cfg("retail_checkout"), queue_mode="single"), seeds=[1, 2],
                       workers=1)
    assert res.kpis["transactions_per_h"].median > 50
    assert any("snake" in line for line in res.assumptions)


def test_event_assigned_seating_walks_further_than_free_seating():
    # fewer guests than seats: free seating fills the tables nearest the desk, assigned tables are anywhere
    cfg = _cfg("event_arrival", demand=DemandProfile.window(120, 0, 45, "normal", start_time="18:30"))
    free = run_scenario(event_layout(), cfg, seeds=SEEDS, workers=1)
    assigned = run_scenario(event_layout(), _with_params(cfg, seating="assigned"), seeds=SEEDS, workers=1)
    assert assigned.kpis["walk_m_per_customer"].median > free.kpis["walk_m_per_customer"].median + 2.0
    assert free.kpis["unseated_guests"].median == 0


def test_warehouse_batching_reduces_walking_per_order():
    template, cfg, geom, _ = prepare(warehouse_layout(), _cfg("warehouse_picking"))
    batch = _with_params(cfg, batch_size=4)
    single = [simulate(geom, cfg, template, s).kpis["walk_m_per_order"] for s in SEEDS]
    batched = [simulate(geom, batch, template, s).kpis["walk_m_per_order"] for s in SEEDS]
    assert sum(batched) < sum(single)


def test_jupedsim_request_falls_back_to_grid():
    res = run_scenario(cafe_layout(), _cfg("cafe_service", movement="jupedsim"), seeds=[1], workers=1)
    assert res.evacuation is not None and res.evacuation["evacuation_s"] > 0
    assert res.evacuation["engine"] in ("grid", "jupedsim")


def test_layout_dict_input_and_validation_roundtrip():
    lay = Layout.model_validate(cafe_layout().model_dump(mode="json"))
    res = run_single(lay.model_dump(mode="json"), _cfg("cafe_service").model_dump(mode="json"), 1)
    assert res.kpis["arrivals"] > 0 and res.events > 0
