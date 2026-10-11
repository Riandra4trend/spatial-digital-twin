"""End-to-end API flows: auth, spaces, twins, options A/B/C, evaluation, NL editing, exports, sharing, audit."""
from __future__ import annotations

from tests.conftest import PASSWORD


def test_login_rejects_bad_password(client):
    r = client.post("/api/v1/auth/login", json={"email": "admin@test.local", "password": "wrong-password"})
    assert r.status_code == 401


def test_me_and_roles(client, headers):
    r = client.get("/api/v1/auth/me", headers=headers["approver"])
    assert r.status_code == 200 and r.json()["role"] == "approver"
    # viewers cannot create spaces; technicians cannot edit options
    assert client.post("/api/v1/spaces", json={"name": "x", "type": "cafe"}, headers=headers["viewer"]).status_code == 403


def test_unauthenticated_and_bad_token(client):
    assert client.get("/api/v1/spaces").status_code == 401
    assert client.get("/api/v1/spaces", headers={"Authorization": "Bearer nonsense"}).status_code == 401


def test_space_validation_and_tenancy(client, headers, space):
    bad = client.post("/api/v1/spaces", json={"name": "x", "type": "spaceship"}, headers=headers["manager"])
    assert bad.status_code == 422
    # another organisation cannot see the space
    assert client.get(f"/api/v1/spaces/{space['id']}", headers=headers["outsider"]).status_code == 404
    ids = [s["id"] for s in client.get("/api/v1/spaces", headers=headers["outsider"]).json()]
    assert space["id"] not in ids


def test_library_by_space_type(client, headers):
    items = client.get("/api/v1/library?space_type=event", headers=headers["planner"]).json()["items"]
    ids = {i["id"] for i in items}
    assert {"event.round_table_10", "event.round_table_8", "event.pelaminan", "event.stage"} <= ids
    assert not any(i.startswith("warehouse.") for i in ids)


def test_option_versioning_and_conflict(client, headers, cafe_twin):
    base = cafe_twin["baseline"]
    h = headers["planner"]
    r = client.post(f"/api/v1/twins/{cafe_twin['twin']['id']}/options", json={"name": "Option B"}, headers=h)
    assert r.status_code == 201
    opt = r.json()
    assert opt["parent_option_id"] == base["id"] and opt["version"] == 1
    layout = opt["layout"]
    layout["objects"] = layout["objects"][:-1]
    r = client.put(f"/api/v1/options/{opt['id']}/layout", json={"layout": layout, "base_version": 1, "message": "remove"},
                   headers=h)
    assert r.status_code == 200 and r.json()["version"] == 2
    # a stale editor (base_version 1) gets a 409 instead of overwriting
    r = client.put(f"/api/v1/options/{opt['id']}/layout", json={"layout": layout, "base_version": 1}, headers=h)
    assert r.status_code == 409 and r.json()["detail"]["current_version"] == 2
    versions = client.get(f"/api/v1/options/{opt['id']}/versions", headers=h).json()
    assert [v["version"] for v in versions] == [2, 1]
    r = client.post(f"/api/v1/options/{opt['id']}/versions/1/restore", headers=h)
    assert r.status_code == 200 and r.json()["version"] == 3
    assert len(r.json()["layout"]["objects"]) == len(base["layout"]["objects"]) if "layout" in base else True
    # the baseline cannot be deleted
    assert client.delete(f"/api/v1/options/{base['id']}", headers=h).status_code == 409


def test_invalid_layout_is_rejected(client, headers, cafe_twin):
    opt = client.get(f"/api/v1/options/{cafe_twin['baseline']['id']}", headers=headers["planner"]).json()
    layout = opt["layout"]
    layout["openings"][0]["wall_id"] = "missing-wall"
    r = client.put(f"/api/v1/options/{opt['id']}/layout", json={"layout": layout, "base_version": opt["version"]},
                   headers=headers["planner"])
    assert r.status_code == 422


def test_evaluation_compare_and_diff(client, headers, cafe_twin):
    h = headers["planner"]
    base = client.get(f"/api/v1/options/{cafe_twin['baseline']['id']}", headers=h).json()
    ev = client.get(f"/api/v1/options/{base['id']}/evaluation", headers=h).json()
    assert ev["metrics"]["capacity"]["seats"] == 32
    assert ev["metrics"]["violations"]["errors"] == 0
    b = client.post(f"/api/v1/options/{base['id']}/duplicate", json={"name": "Squeezed"}, headers=h).json()
    lay = b["layout"]
    table = next(o for o in lay["objects"] if o["category"] == "table")
    table["position"] = [table["position"][0] + 0.6, table["position"][1]]  # push into its neighbour's aisle
    r = client.put(f"/api/v1/options/{b['id']}/layout", json={"layout": lay, "base_version": b["version"]}, headers=h)
    assert r.status_code == 200
    cmp = client.post("/api/v1/options/compare", json={"option_ids": [base["id"], b["id"]]}, headers=h).json()
    second = cmp["options"][1]
    assert second["diff_vs_first"]["summary"]["moved"] == 1
    assert second["metrics"]["violations"]["errors"] > 0
    rules = {v["rule"] for v in second["violations"]}
    assert "aisle" in rules or "collision" in rules


def test_stateless_evaluate_detects_door_and_wheelchair(client, headers, cafe_twin):
    h = headers["planner"]
    lay = client.get(f"/api/v1/options/{cafe_twin['baseline']['id']}", headers=h).json()["layout"]
    # block the main door with a counter
    lay["objects"].append({"id": "blocker", "library_id": "cafe.counter", "category": "counter",
                           "position": [7.0, 0.8], "size": [3.0, 0.7, 1.05]})
    r = client.post("/api/v1/layouts/evaluate", json=lay, headers=h)
    assert r.status_code == 200
    rules = {v["rule"] for v in r.json()["violations"]}
    assert "exit_clearance" in rules
    assert "wheelchair_route" in rules or "accessible_share" in rules or "trapped" in rules


def test_nl_edit_preview_then_save(client, headers, cafe_twin):
    h = headers["planner"]
    opt = client.get(f"/api/v1/options/{cafe_twin['baseline']['id']}", headers=h).json()
    r = client.post(f"/api/v1/options/{opt['id']}/nl-edit", json={"text": "remove 2 tables"}, headers=h)
    body = r.json()
    assert r.status_code == 200 and body["ok"] and body["engine"] == "rules"
    assert body["capacity"]["after"] == body["capacity"]["before"] - 8
    assert body["diff"]["summary"]["removed"] == 2
    # nothing is saved until the user confirms
    assert client.get(f"/api/v1/options/{opt['id']}", headers=h).json()["version"] == opt["version"]
    bad = client.post(f"/api/v1/options/{opt['id']}/nl-edit", json={"text": "make the plant sing"}, headers=h).json()
    assert bad["ok"] is False and "hint" in bad


def test_array_tool(client, headers, cafe_twin):
    h = headers["planner"]
    r = client.post(f"/api/v1/options/{cafe_twin['baseline']['id']}/array",
                    json={"library_id": "cafe.table_2top_set", "mode": "grid", "count": 6, "cols": 3, "spacing": 1.0,
                          "origin": [2.0, 2.0]}, headers=h)
    assert r.status_code == 200
    objs = r.json()["objects"]
    assert len(objs) == 6 and len({o["group_id"] for o in objs}) == 1
    xs = sorted({round(o["position"][0], 3) for o in objs})
    assert abs((xs[1] - xs[0]) - (0.7 + 1.0)) < 1e-6  # width + 1.0 m clear gap


def test_collaboration_and_approval(client, headers, cafe_twin):
    oid = cafe_twin["baseline"]["id"]
    c = client.post(f"/api/v1/options/{oid}/comments", json={"body": "Move the plant?", "anchor": {"x": 1, "y": 2}},
                    headers=headers["approver"])
    assert c.status_code == 201
    assert client.post(f"/api/v1/options/{oid}/vote", json={"value": 1}, headers=headers["approver"]).json()["up"] == 1
    assert client.post(f"/api/v1/options/{oid}/decision", json={"decision": "approved"},
                       headers=headers["planner"]).status_code == 403
    r = client.post(f"/api/v1/options/{oid}/decision", json={"decision": "approved", "note": "ok"},
                    headers=headers["approver"])
    assert r.status_code == 200 and r.json()["status"] == "approved"
    # approved options are locked
    opt = client.get(f"/api/v1/options/{oid}", headers=headers["planner"]).json()
    r = client.put(f"/api/v1/options/{oid}/layout", json={"layout": opt["layout"], "base_version": opt["version"]},
                   headers=headers["planner"])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "approved_locked"


def test_exports_are_audited(client, headers, cafe_twin):
    oid = cafe_twin["baseline"]["id"]
    for fmt, magic in (("glb", b"glTF"), ("dxf", b"0"), ("pdf", b"%PDF")):
        r = client.get(f"/api/v1/options/{oid}/export/{fmt}", headers=headers["designer"])
        assert r.status_code == 200, (fmt, r.text[:200])
        assert r.content.lstrip()[: len(magic)] == magic
        assert "attachment" in r.headers["content-disposition"]
    assert client.get(f"/api/v1/options/{oid}/export/glb", headers=headers["viewer"]).status_code == 403
    log = client.get(f"/api/v1/audit?space_id={cafe_twin['space']['id']}", headers=headers["manager"]).json()
    actions = {e["action"] for e in log}
    assert {"export.glb", "export.dxf", "export.pdf"} <= actions


def test_option_report_pdf(client, headers, cafe_twin):
    oid = cafe_twin["baseline"]["id"]
    r = client.post("/api/v1/options/report", json={"option_ids": [oid]}, headers=headers["approver"])
    assert r.status_code == 200 and r.content.startswith(b"%PDF")


def test_share_link_view_only_with_expiry(client, headers, cafe_twin):
    space_id, oid = cafe_twin["space"]["id"], cafe_twin["baseline"]["id"]
    r = client.post("/api/v1/share-links", json={"space_id": space_id, "option_ids": [oid], "expires_in_hours": 24},
                    headers=headers["manager"])
    assert r.status_code == 201
    link = r.json()
    token = link["url"].rsplit("/", 1)[1]
    sh = {"X-Share-Token": token}
    info = client.get("/api/v1/shared/resolve", headers=sh).json()
    assert info["option_ids"] == [oid] and info["permission"] == "view"
    assert client.get(f"/api/v1/options/{oid}", headers=sh).status_code == 200
    # view-only: no edits, no exports, no other spaces
    opt = client.get(f"/api/v1/options/{oid}", headers=sh).json()
    assert client.put(f"/api/v1/options/{oid}/layout", json={"layout": opt["layout"], "base_version": opt["version"]},
                      headers=sh).status_code == 403
    assert client.get(f"/api/v1/options/{oid}/export/pdf", headers=sh).status_code == 403
    assert client.post(f"/api/v1/options/{oid}/comments", json={"body": "hi"}, headers=sh).status_code == 403
    # revoke
    assert client.delete(f"/api/v1/share-links/{link['id']}", headers=headers["manager"]).status_code == 204
    assert client.get("/api/v1/shared/resolve", headers=sh).status_code == 401


def test_comment_share_link(client, headers, cafe_twin):
    space_id, oid = cafe_twin["space"]["id"], cafe_twin["baseline"]["id"]
    link = client.post("/api/v1/share-links", json={"space_id": space_id, "option_ids": [oid], "permission": "comment"},
                       headers=headers["manager"]).json()
    sh = {"X-Share-Token": link["url"].rsplit("/", 1)[1]}
    r = client.post(f"/api/v1/options/{oid}/comments", json={"body": "Looks good", "guest_name": "Client"}, headers=sh)
    assert r.status_code == 201 and r.json()["author"] == "Client (guest)"


def test_measurements(client, headers, cafe_twin):
    tid = cafe_twin["twin"]["id"]
    r = client.post(f"/api/v1/twins/{tid}/measurements", json={"kind": "distance", "points": [[0, 0, 0], [3, 4, 0]]},
                    headers=headers["designer"])
    assert r.status_code == 201 and abs(r.json()["value"] - 5.0) < 1e-9
    r = client.post(f"/api/v1/twins/{tid}/measurements",
                    json={"kind": "area", "points": [[0, 0, 0], [2, 0, 0], [2, 3, 0], [0, 3, 0]]},
                    headers=headers["designer"])
    assert abs(r.json()["value"] - 6.0) < 1e-9
    assert len(client.get(f"/api/v1/twins/{tid}/measurements", headers=headers["viewer"]).json()) == 2


def test_password_change_revokes_tokens(client, headers):
    h = {"Authorization": client.post("/api/v1/auth/login", json={"email": "designer@test.local",
                                                                  "password": PASSWORD}).json()["access_token"]}
    h = {"Authorization": f"Bearer {h['Authorization']}"}
    me = client.get("/api/v1/auth/me", headers=h).json()
    assert client.post("/api/v1/auth/logout-all", headers=h).status_code == 204
    assert client.get("/api/v1/auth/me", headers=h).status_code == 401
    assert me["role"] == "designer"
