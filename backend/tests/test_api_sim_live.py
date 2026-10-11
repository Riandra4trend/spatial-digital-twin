"""What-if simulation and live layer through the API."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.db import SessionLocal
from app.models import TrackPoint
from tests.conftest import drain_jobs


def test_simulation_templates_and_run(client, headers, cafe_twin):
    h = headers["planner"]
    tpls = client.get("/api/v1/simulation/templates?space_type=cafe", headers=h).json()
    assert {t["id"] for t in tpls} >= {"cafe_service"}
    sid = cafe_twin["space"]["id"]
    oid = cafe_twin["baseline"]["id"]
    r = client.post(f"/api/v1/spaces/{sid}/scenarios", json={
        "name": "Lunch", "option_id": oid, "template": "cafe_service", "config": {"seeds": 2, "duration_min": 90}},
        headers=h)
    assert r.status_code == 201, r.text
    sc = r.json()
    bad = client.post(f"/api/v1/spaces/{sid}/scenarios", json={"name": "x", "option_id": oid, "template": "nope"},
                      headers=h)
    assert bad.status_code == 422
    run = client.post(f"/api/v1/scenarios/{sc['id']}/runs", json={}, headers=h).json()
    assert run["status"] == "queued"
    drain_jobs()
    run = client.get(f"/api/v1/runs/{run['id']}", headers=h).json()
    assert run["status"] == "done", run["error"]
    kpis = run["results"]["kpis"]
    assert kpis["throughput_per_h"]["median"] > 0
    assert kpis["throughput_per_h"]["p10"] <= kpis["throughput_per_h"]["median"] <= kpis["throughput_per_h"]["p90"]
    assert run["summary"]
    # calibration against observed numbers (PRD: ±15 %)
    cal = client.post(f"/api/v1/runs/{run['id']}/calibrate",
                      json={"observed": {"avg_wait_min": kpis["avg_wait_min"]["median"] or 1.0}}, headers=h)
    assert cal.status_code == 200, cal.text
    # viewers cannot run simulations
    assert client.post(f"/api/v1/scenarios/{sc['id']}/runs", json={}, headers=headers["viewer"]).status_code == 403


def test_natural_language_what_if(client, headers, cafe_twin):
    h = headers["planner"]
    sid, oid = cafe_twin["space"]["id"], cafe_twin["baseline"]["id"]
    r = client.post(f"/api/v1/spaces/{sid}/what-if", json={"text": "What happens if I remove 2 tables and add 1 more cashier?",
                                                           "option_id": oid}, headers=h)
    assert r.status_code == 202, r.text
    body = r.json()
    assert any(a["ok"] for a in body["layout_edits"])
    assert any("cashier" in c for c in body["scenario_changes"])
    drain_jobs()
    run = client.get(f"/api/v1/runs/{body['run_id']}", headers=h).json()
    assert run["status"] == "done", run["error"]
    assert "comparison" in run["results"] and run["summary"]
    base = client.get(f"/api/v1/runs/{body['baseline_run_id']}", headers=h).json()
    assert base["status"] == "done"
    # the temporary what-if option does not clutter the option list
    names = [o["name"] for o in client.get(f"/api/v1/twins/{cafe_twin['twin']['id']}/options", headers=h).json()]
    assert not any(n.startswith("What-if") for n in names)


def test_live_ingest_fuses_overlapping_cameras(client, headers, cafe_twin):
    sid = cafe_twin["space"]["id"]
    m = headers["manager"]
    cams = []
    for name, ext in (("Counter cam", "cam-a"), ("Door cam", "cam-b")):
        r = client.post(f"/api/v1/spaces/{sid}/cameras", json={"name": name, "external_id": ext,
                                                                "image_size": [1000, 1000]}, headers=m)
        assert r.status_code == 201
        cams.append(r.json())
    # identical, simple calibration: 100 px per metre, image y down → floor y up
    img = [(0, 1000), (1000, 1000), (1000, 0), (0, 0)]
    floor = [(0, 0), (10, 0), (10, 10), (0, 10)]
    for c in cams:
        r = client.post(f"/api/v1/cameras/{c['id']}/calibrate/manual", json={"image_points": img, "floor_points": floor},
                        headers=m)
        assert r.status_code == 200 and r.json()["status"] == "calibrated"
    key = client.post("/api/v1/api-keys", json={"name": "prd1", "scopes": ["live:ingest", "read"], "space_id": sid},
                      headers=headers["admin"]).json()["key"]
    k = {"Authorization": f"Bearer {key}"}
    now = datetime.now(timezone.utc)
    # the same customer seen by both cameras 20 cm apart, plus an employee seen only by camera B
    batch = {"space_id": sid, "frames": [
        {"camera_id": "cam-a", "t": now.isoformat(), "detections": [{"track_id": "a1", "foot": [500, 500], "role": "customer"}]},
        {"camera_id": "cam-b", "t": now.isoformat(), "detections": [
            {"track_id": "b7", "foot": [520, 500], "role": "customer"},
            {"track_id": "b8", "foot": [800, 200], "role": "employee"}]},
        {"camera_id": "unknown-cam", "t": now.isoformat(), "detections": [{"foot": [1, 1]}]},
    ], "alerts": [{"kind": "queue_long", "message": "Queue over 6 people", "camera_id": "cam-a", "foot": [500, 900]}]}
    r = client.post("/api/v1/live/ingest", json=batch, headers=k)
    assert r.status_code == 200, r.text
    assert r.json()["accepted"] == 3 and r.json()["unknown_cameras"] == ["unknown-cam"]
    snap = client.get(f"/api/v1/spaces/{sid}/live", headers=m).json()
    roles = sorted(a["role"] for a in snap["avatars"])
    assert roles == ["customer", "employee"]          # two people, not three: the customer was fused
    fused = next(a for a in snap["avatars"] if a["role"] == "customer")
    assert fused["cameras"] == 2 and abs(fused["x"] - 5.1) < 0.15 and abs(fused["y"] - 5.0) < 0.15
    assert snap["alerts"] and snap["alerts"][0]["kind"] == "queue_long"
    # an ingest key cannot edit layouts
    assert client.put(f"/api/v1/options/{cafe_twin['baseline']['id']}/layout", json={}, headers=k).status_code in (403, 422)


def test_replay_heatmap_routes(client, headers, cafe_twin):
    sid = cafe_twin["space"]["id"]
    t0 = datetime(2026, 9, 1, 8, 0, tzinfo=timezone.utc)
    with SessionLocal() as db:
        for k in range(120):  # one customer walks from the entrance to the counter, one second per step
            db.add(TrackPoint(space_id=sid, t=t0 + timedelta(seconds=k), track_id="t1", x=7.0, y=0.6 + 0.06 * k,
                              role="customer"))
            db.add(TrackPoint(space_id=sid, t=t0 + timedelta(seconds=k), track_id="t2", x=9.3, y=7.0, role="customer"))
        db.commit()
    h = headers["manager"]
    q = f"start={t0.isoformat()}&end={(t0 + timedelta(minutes=5)).isoformat()}".replace("+", "%2B")
    rep = client.get(f"/api/v1/spaces/{sid}/replay?{q}&step=2", headers=h).json()
    assert rep["tracks"] == 2 and len(rep["frames"]) == 60
    hm = client.get(f"/api/v1/spaces/{sid}/heatmap?{q}&cell=0.5", headers=h).json()
    assert hm["samples"] == 240 and hm["max"] >= 100      # the queuing customer dwelt in one cell
    routes = client.get(f"/api/v1/spaces/{sid}/routes?{q}", headers=h).json()
    assert routes["tracks"] == 2 and routes["routes"]
    cmp = client.get(f"/api/v1/spaces/{sid}/periods/compare?a_start={t0.isoformat()}&a_end={(t0 + timedelta(minutes=5)).isoformat()}"
                     f"&b_start={(t0 + timedelta(hours=1)).isoformat()}&b_end={(t0 + timedelta(hours=1, minutes=5)).isoformat()}"
                     .replace("+", "%2B"), headers=h).json()
    assert cmp["a"]["stats"]["visitors"] == 2 and cmp["b"]["stats"]["visitors"] == 0
    dem = client.get(f"/api/v1/spaces/{sid}/demand?{q}", headers=h)
    assert dem.status_code == 200 and dem.json()["arrivals"] >= 1
    bad = client.get(f"/api/v1/spaces/{sid}/replay?start={t0.isoformat()}&end={t0.isoformat()}".replace("+", "%2B"),
                     headers=h)
    assert bad.status_code == 422
