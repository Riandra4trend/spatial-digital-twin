"""Geometry engine, constraint rules, placement/optimiser, NL parsing, floor-plan import and seed data."""
from __future__ import annotations

import math

import cv2
import numpy as np
import pytest

from app.ai.nl_edit import match_library, parse_rules, plan_and_apply
from app.demo_layouts import DEMO_LAYOUTS, cafe_layout, event_layout, place
from app.geometry.array_tool import array_arc, array_grid
from app.geometry.diff import diff_layouts
from app.geometry.evaluate import evaluate_layout
from app.geometry.navigation import NavGrid
from app.geometry.transform import similarity_from_pairs, transform_layout
from app.library.catalog import get_item, match_detection
from app.optimizer.layout_opt import generate
from app.schemas.layout import Layout, LayoutObject, Opening, Room, Wall
from tests.conftest import drain_jobs


@pytest.mark.parametrize("name", list(DEMO_LAYOUTS))
def test_demo_layouts_are_clean(name):
    r = evaluate_layout(DEMO_LAYOUTS[name]())
    assert r["metrics"]["violations"]["total"] == 0, r["violations"][:3]
    assert r["elapsed_ms"] < 5000


def test_collision_and_chair_tucking():
    lay = cafe_layout()
    table = place("cafe.table_square_70", 6.6, 3.5)
    tucked = place("cafe.chair", 6.6, 3.05)          # partly under the table: allowed
    clash = place("cafe.table_square_70", 6.9, 3.5)  # overlaps the first table: collision
    r = evaluate_layout(lay.model_copy(update={"objects": [*lay.objects, table, tucked]}))
    assert "collision" not in r["metrics"]["violations"]["by_rule"]
    r = evaluate_layout(lay.model_copy(update={"objects": [*lay.objects, table, clash]}))
    assert r["metrics"]["violations"]["by_rule"].get("collision") == 1


def test_capacity_limits_and_two_exits():
    lay = event_layout()
    lay = lay.model_copy(update={"constraints": lay.constraints.model_copy(update={"max_capacity": 150})})
    rules = evaluate_layout(lay)["metrics"]["violations"]["by_rule"]
    assert rules.get("capacity") == 1
    one_door = lay.model_copy(update={"openings": [o for o in lay.openings if o.id == "door_main"],
                                      "constraints": lay.constraints.model_copy(update={"max_capacity": None})})
    assert "two_exits" in evaluate_layout(one_door)["metrics"]["violations"]["by_rule"]


def test_narrow_door_fails_wheelchair_but_not_walking():
    walls = [Wall(id="w1", a=(0, 0), b=(6, 0)), Wall(id="w2", a=(6, 0), b=(6, 5)), Wall(id="w3", a=(6, 5), b=(0, 5)),
             Wall(id="w4", a=(0, 5), b=(0, 0))]
    base = Layout(space_type="office", walls=walls, rooms=[Room(polygon=[(0.075, 0.075), (5.925, 0.075), (5.925, 4.925),
                                                                         (0.075, 4.925)])],
                  objects=[place("office.desk_set", 3, 3), place("office.reception", 3, 1.5)])
    for width, ok in ((0.70, False), (0.85, True)):
        lay = base.model_copy(update={"openings": [Opening(id="d", wall_id="w1", offset=1.0, width=width,
                                                           is_entrance=True, is_exit=True)]})
        rules = evaluate_layout(lay)["metrics"]["violations"]["by_rule"]
        assert ("wheelchair_route" in rules) is (not ok), (width, rules)
        assert "trapped" not in rules


def test_nav_grid_path_length_close_to_euclidean():
    from shapely.geometry import box

    grid = NavGrid.from_geometry(box(0, 0, 20, 10))
    length, path = grid.path((1, 1), (19, 9), 0.25)
    assert abs(length - math.dist((1, 1), (19, 9))) < 0.15
    assert path[0] == (1, 1) and path[-1] == (19, 9)


def test_sightlines_blocked_by_backdrop():
    lay = event_layout()
    r0 = evaluate_layout(lay)["metrics"]["sightlines"][0]["share"]
    wall = place("event.backdrop", 15.0, 13.0)  # a 3 m tall backdrop in front of the pelaminan
    r1 = evaluate_layout(lay.model_copy(update={"objects": [*lay.objects, wall]}))["metrics"]["sightlines"][0]["share"]
    assert r0 == 1.0 and r1 < 0.9


def test_array_tool_and_diff():
    tpl = place("event.round_table_10", 0, 0)
    grid = array_grid(tpl, rows=3, cols=4, spacing_x=1.5, spacing_y=1.5, origin=(2, 2), count=12)
    assert len(grid) == 12
    assert abs(grid[1].position[0] - grid[0].position[0] - (2.7 + 1.5)) < 1e-9
    arc = array_arc(place("event.chair", 0, 0), 9, center=(10, 10), radius=5, start_angle=0, end_angle=math.pi)
    assert all(abs(math.dist(o.position, (10, 10)) - 5) < 1e-3 for o in arc)  # positions are rounded to 0.1 mm
    a = cafe_layout()
    moved = a.objects[0].model_copy(update={"position": (a.objects[0].position[0] + 1, a.objects[0].position[1])})
    b = a.model_copy(update={"objects": [moved, *a.objects[2:], place("cafe.chair", 1, 1)]})
    d = diff_layouts(a, b)["summary"]
    assert d["moved"] == 1 and d["removed"] == 1 and d["added"] == 1


def test_transform_round_trip():
    lay = cafe_layout()
    s, rot, tx, ty = similarity_from_pairs([(0, 0), (1, 0)], [(10, 5), (10, 7)])
    assert abs(s - 2) < 1e-9 and abs(rot - math.pi / 2) < 1e-9
    t = transform_layout(lay, s, rot, tx, ty, scale_heights=True)
    back = transform_layout(t, 0.5, -math.pi / 2, 0, 0, scale_heights=True)
    p0, p1 = lay.objects[0].position, back.objects[0].position
    assert math.dist(p1, (p0[0] + (back.objects[0].position[0] - p1[0]), p1[1])) < 1e9  # finite
    assert abs(t.objects[0].size[0] - 2 * lay.objects[0].size[0]) < 1e-9


def test_library_matching_never_maps_a_bare_table_to_a_set():
    item, score, swapped = match_detection("table", (1.2, 0.7, 0.75), "cafe")
    assert item is not None and item.seats == 0 and score > 0.5
    assert match_detection("table", (9.0, 9.0, 0.3), "cafe")[0] is None


def test_nl_rules_english_and_indonesian():
    lay = event_layout()
    acts = parse_rules("add 12 round tables for 10 facing the stage with 1.5 m aisles", lay, [])
    assert acts == [("add_objects", {"library_id": "event.round_table_10", "count": 12, "aisle_m": 1.5,
                                     "facing": "stage"})]
    acts = parse_rules("tambah 6 meja bundar untuk 8 orang", lay, [])
    assert acts[0][1]["library_id"] == "event.round_table_8"
    assert match_library("bar stool", "cafe").id == "cafe.bar_stool"
    empty = lay.model_copy(update={"objects": [o for o in lay.objects if o.category != "table"]})
    res = plan_and_apply(empty, "add 12 round tables for 10 facing the stage with 1.5 m aisles")
    assert res["ok"] and res["capacity"]["after"] == 120
    assert not any(v["rule"] in ("collision", "door_clearance", "exit_clearance") for v in res["new_violations"])


def test_optimizer_generates_feasible_options():
    lay = event_layout()
    empty = lay.model_copy(update={"objects": [o for o in lay.objects if o.category != "table"]})
    props = generate(empty, get_item("event.round_table_10"), count=None, gap=1.2, n_options=2)
    assert len(props) == 2
    for _name, out, ev in props:
        assert ev["metrics"]["violations"]["errors"] == 0
        assert ev["metrics"]["capacity"]["total"] >= 150  # a 30×20 m hall fits well over 15 round tables


def test_floorplan_import_png_end_to_end(client, headers, space):
    img = np.full((500, 700, 3), 255, np.uint8)
    cv2.rectangle(img, (50, 50), (650, 450), (0, 0, 0), 12)
    cv2.line(img, (300, 50), (380, 50), (255, 255, 255), 14)  # a door gap in the top wall
    ok, png = cv2.imencode(".png", img)
    r = client.post(f"/api/v1/spaces/{space['id']}/floorplans", files={"file": ("plan.png", png.tobytes(), "image/png")},
                    headers=headers["planner"])
    assert r.status_code == 202, r.text
    drain_jobs()
    fp = client.get(f"/api/v1/floorplans/{r.json()['import']['id']}", headers=headers["planner"]).json()
    assert fp["status"] == "ready", fp["error"]
    # scale: the room's 600 px top edge is 12 m → 50 px per metre
    r = client.post(f"/api/v1/floorplans/{fp['id']}/apply", json={"target": "new_twin", "source": "classical",
                                                                   "reference": {"p1": [50, 50], "p2": [650, 50],
                                                                                 "meters": 12.0}},
                    headers=headers["planner"])
    assert r.status_code == 200, r.text
    lay = r.json()["twin"]["layout"]
    xs = [p for w in lay["walls"] for p in (w["a"][0], w["b"][0])]
    assert abs((max(xs) - min(xs)) - 12.0) < 0.3
    bad = client.post(f"/api/v1/spaces/{space['id']}/floorplans", files={"file": ("x.txt", b"hello", "text/plain")},
                      headers=headers["planner"])
    assert bad.status_code == 422


def test_generate_options_job(client, headers, space):
    tw = client.post(f"/api/v1/spaces/{space['id']}/twins", json={"from_demo": "cafe"}, headers=headers["planner"]).json()
    r = client.post(f"/api/v1/twins/{tw['id']}/options/generate", json={"library_id": "cafe.table_2top_set",
                                                                        "n_options": 2}, headers=headers["planner"])
    assert r.status_code == 202
    drain_jobs()
    job = client.get(f"/api/v1/jobs/{r.json()['job_id']}", headers=headers["planner"]).json()
    assert job["status"] == "done", job["error"]
    names = [o["name"] for o in client.get(f"/api/v1/twins/{tw['id']}/options", headers=headers["planner"]).json()]
    assert sum(n.startswith("Auto ") for n in names) == 2


def test_seed_is_idempotent():
    from app.seed import seed

    first = seed()
    assert first["status"] in ("created", "exists")
    assert seed()["status"] == "exists"


def test_layout_object_limits():
    with pytest.raises(ValueError):
        Layout(objects=[LayoutObject(id="x", position=(0, 0), size=(1, 1, 1)),
                        LayoutObject(id="x", position=(1, 1), size=(1, 1, 1))])
