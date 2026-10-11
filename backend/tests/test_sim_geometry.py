"""Simulation geometry (walking network, queue slots, seats, pick locations) and the crowd model."""
from __future__ import annotations

import math
import pickle

import numpy as np
import pytest

from app.demo_layouts import cafe_layout, event_layout, retail_layout, warehouse_layout
from app.sim.crowd import (
    CrowdTracker, DensityGrid, find_hotspots, fruin_los, weidmann_factor,
)
from app.sim.geometry import build_geometry, object_role
from app.sim.templates import TEMPLATES


def _geometry(template_id: str, layout):
    t = TEMPLATES[template_id]
    return build_geometry(layout, t.geometry_options(t.default_config()))


@pytest.fixture(scope="module")
def cafe_geom():
    return _geometry("cafe_service", cafe_layout())


def test_cafe_network(cafe_geom):
    g = cafe_geom
    order = g.station("order")
    assert order is not None and order.label == "Cashier" and order.role == "cashier"
    # the 'Order point' key point marks where customers stand at the till
    assert math.dist(g.node_pos[order.node], (9.3, 7.9)) < 0.3
    pickup = g.station("pickup")
    assert pickup is not None and pickup.label == "Espresso bar" and len(pickup.spots) >= 6
    assert len(g.seat_groups) == 8 and {s.capacity for s in g.seat_groups} == {4}
    assert g.kitchen is not None and len(g.entrances) == 1 and len(g.exits) == 2
    assert np.isfinite(g.dist).all()
    assert np.allclose(np.diag(g.dist), 0.0)
    sources = [i for i, k in enumerate(g.node_kinds) if k != "slot"]
    assert np.allclose(g.dist[np.ix_(sources, sources)], g.dist[np.ix_(sources, sources)].T)
    # walking distances respect obstacles: never shorter than the straight line
    for a in sources:
        for b in sources:
            assert g.dist[a, b] >= math.dist(g.node_pos[a], g.node_pos[b]) - 0.2
    path = g.path(g.entrances[0], order.node)
    assert path[0] == g.node_pos[g.entrances[0]] and path[-1] == g.node_pos[order.node]
    assert g.path(order.node, g.entrances[0]) == tuple(reversed(path))
    assert pickle.loads(pickle.dumps(g)).n_nodes == g.n_nodes


def test_cafe_queue_slots_form_a_line_away_from_the_till(cafe_geom):
    g = cafe_geom
    order = g.station("order")
    slots = order.slots
    assert 10 <= len(slots) <= 40
    zone = (8.5, 6.6, 10.4, 8.2)
    in_zone = [s for s in slots[:5] if zone[0] <= g.node_pos[s][0] <= zone[2] and zone[1] <= g.node_pos[s][1] <= zone[3]]
    assert len(in_zone) == 5, "the line starts inside the marked queue zone"
    pts = [g.node_pos[s] for s in slots]
    assert all(math.dist(p, q) >= 0.45 for i, p in enumerate(pts) for q in pts[i + 1:])
    assert g.dist[order.node, slots[0]] < g.dist[order.node, slots[-1]]
    # beyond the zone the line heads toward the entrance
    ent = g.entrances[0]
    assert g.dist[slots[-1], ent] < g.dist[slots[0], ent]


def test_queue_without_zone_follows_path_to_entrance():
    lay = cafe_layout()
    lay.zones = [z for z in lay.zones if z.kind != "queue"]
    g = _geometry("cafe_service", lay)
    order = g.station("order")
    ent = g.entrances[0]
    first = order.slots[:8]
    assert len(first) == 8
    d_ent = [g.dist[s, ent] for s in first]
    assert all(b < a for a, b in zip(d_ent, d_ent[1:])), "each place in line is closer to the entrance"
    gaps = [math.dist(g.node_pos[a], g.node_pos[b]) for a, b in zip(first, first[1:])]
    assert all(0.45 <= gap <= 0.95 for gap in gaps)


def test_retail_network():
    g = _geometry("retail_checkout", retail_layout())
    lanes = g.stations_named("lane")
    assert [s.label for s in lanes] == ["Checkout 1", "Checkout 2", "Checkout 3"]
    kiosks = g.station("self")
    assert kiosks is not None and kiosks.servers == 2 and kiosks.role == "self_checkout"
    # customers approach the lanes from the shop floor (north), not from the exit side
    assert all(g.node_pos[s.node][1] > 3.3 for s in lanes)
    assert all(len(s.slots) >= 10 for s in lanes + [kiosks])
    gondolas = [loc for loc in g.locations if loc.object_id and "Gondola" in loc.label]
    assert len(gondolas) == 12  # 6 double-sided gondola runs, both sides
    assert all(len(loc.spots) == 4 for loc in gondolas)  # 3.6 m faces: a spot every 0.9 m
    fridges = [loc for loc in g.locations if loc.category == "fridge"]
    assert len(fridges) == 5 and all(g.node_pos[loc.node][1] < 14.5 for loc in fridges)


def test_event_network():
    g = _geometry("event_arrival", event_layout())
    desk = g.station("registration")
    assert desk is not None and desk.servers == 1 and len(desk.slots) >= 16
    assert math.dist(g.node_pos[desk.node], (12.6, 1.3)) < 0.3
    assert len(g.seat_groups) == 20 and sum(s.capacity for s in g.seat_groups) == 200
    assert g.standing_node is not None and len(g.standing_spots) >= 30
    assert len(g.exits) == 3


def test_warehouse_network():
    g = _geometry("warehouse_picking", warehouse_layout())
    assert len(g.locations) == 60 and all(loc.faces == 6 for loc in g.locations)
    assert g.depot is not None and g.station("packing").servers == 2
    assert np.isfinite(g.dist).all()


def test_object_roles():
    lay = cafe_layout()
    roles = {o.label: object_role(o) for o in lay.objects if o.label}
    assert roles["Cashier"] == "cashier"
    assert roles["Espresso bar"] == "counter"
    assert roles["Kitchen island"] == "kitchen"
    assert roles["Pastry display"] is None


# -- crowd model --------------------------------------------------------------------------------------------------
def test_weidmann_speed_density():
    assert weidmann_factor(0.0) == 1.0
    values = [weidmann_factor(r) for r in (0.5, 1.0, 2.0, 3.0, 4.0)]
    assert all(a > b for a, b in zip(values, values[1:]))
    assert weidmann_factor(0.5) > 0.95
    assert 0.4 < weidmann_factor(2.0) < 0.5
    assert weidmann_factor(6.0) == pytest.approx(0.2)


def test_fruin_levels():
    assert fruin_los(0.2) == "A"
    assert fruin_los(0.5) == "C"
    assert fruin_los(0.8) == "D"
    assert fruin_los(2.5) == "F"
    assert fruin_los(2.0, standing=True) == "D"
    assert fruin_los(6.0, standing=True) == "F"


def _open_grid(cols: int = 10, rows: int = 10) -> DensityGrid:
    n = cols * rows
    return DensityGrid(origin=(0.0, 0.0), cell=0.5, cols=cols, rows=rows, area=np.full(n, 0.25),
                       door_mask=np.zeros(n, dtype=bool))


def test_crowd_tracker_standing_density_and_hotspot():
    grid = _open_grid()
    crowd = CrowdTracker(grid, horizon_s=120.0)
    centre = grid.cell_of(2.6, 2.6)
    token = crowd.stand(centre, 9, 0.0)  # 9 people standing for the whole first minute
    assert crowd.density_at(centre, 10.0) == pytest.approx(9 / 2.25)
    crowd.leave(token, 60.0)
    summary = crowd.summarize(120.0, 0.0)
    assert summary.peak[centre] == pytest.approx(4.0, rel=1e-3)
    assert bool(summary.standing[centre]) and summary.peak_standing == pytest.approx(4.0, rel=1e-3)
    assert summary.peak_walkway == 0.0
    spots = find_hotspots(summary.peak, summary.standing, grid)
    assert spots and spots[0]["kind"] == "standing" and spots[0]["los"] == "E"


def test_crowd_walking_is_slowed_by_people_ahead():
    grid = _open_grid(20, 4)
    path = [(grid.cell_of(0.25 + 0.5 * k, 1.0), 0.5) for k in range(20)]  # 10 m straight walk
    free = CrowdTracker(grid, horizon_s=600.0)
    assert free.walk(path, 0.0, 1.0, 1) == pytest.approx(10.0)
    crowded = CrowdTracker(grid, horizon_s=600.0)
    for k in range(20):
        crowded.stand(path[k][0], 4, 0.0)  # a dense standing crowd all along the corridor
    assert crowded.walk(path, 0.0, 1.0, 1) > 15.0
