"""Phone capture → resumable upload → reconstruction job → review → scale → publish → data deletion."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from app.pipeline.synthetic import write_bundle
from tests.conftest import drain_jobs

CHUNK = 256 * 1024


@pytest.fixture(scope="module")
def bundle(tmp_path_factory) -> tuple[Path, dict]:
    out = tmp_path_factory.mktemp("bundle")
    truth = write_bundle(out, n_frames=120, w=480, h=360)
    return out, truth


def _decl(folder: Path) -> list[dict]:
    files = []
    for name in ("video.mp4", "frames.jsonl", "depth.zip", "manifest.json"):
        data = (folder / name).read_bytes()
        files.append({"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    return files


def _upload(client, h, scan_id: str, folder: Path, name: str) -> None:
    data = (folder / name).read_bytes()
    off = 0
    while off < len(data):
        part = data[off:off + CHUNK]
        r = client.put(f"/api/v1/scans/{scan_id}/files/{name}?offset={off}", content=part,
                       headers={**h, "Content-Type": "application/octet-stream"})
        assert r.status_code == 200, r.text
        off = r.json()["received"]


def test_scan_requires_consent_and_valid_manifest(client, headers, space, bundle):
    folder, _ = bundle
    h = headers["technician"]
    manifest = json.loads((folder / "manifest.json").read_text())
    body = {"kind": "phone_capture", "owner_consent": False, "files": _decl(folder), "manifest": manifest}
    r = client.post(f"/api/v1/spaces/{space['id']}/scans", json=body, headers=h)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "consent_required"
    body.update(owner_consent=True, manifest={**manifest, "pose_convention": "sideways"})
    assert client.post(f"/api/v1/spaces/{space['id']}/scans", json=body, headers=h).status_code == 422
    body.update(manifest=manifest, files=[f for f in _decl(folder) if f["name"] != "frames.jsonl"])
    assert client.post(f"/api/v1/spaces/{space['id']}/scans", json=body, headers=h).status_code == 422
    # viewers cannot upload scans
    body.update(files=_decl(folder))
    assert client.post(f"/api/v1/spaces/{space['id']}/scans", json=body, headers=headers["viewer"]).status_code == 403


def test_full_scan_pipeline(client, headers, space, bundle):
    folder, truth = bundle
    h = headers["technician"]
    manifest = json.loads((folder / "manifest.json").read_text())
    r = client.post(f"/api/v1/spaces/{space['id']}/scans",
                    json={"kind": "phone_capture", "owner_consent": True, "files": _decl(folder), "manifest": manifest},
                    headers=h)
    assert r.status_code == 201, r.text
    scan_id = r.json()["scan"]["id"]

    # resumable protocol: wrong offset → 409 with the received count; duplicate retry is idempotent
    video = (folder / "video.mp4").read_bytes()
    first = video[:CHUNK]
    put = lambda off, data: client.put(f"/api/v1/scans/{scan_id}/files/video.mp4?offset={off}", content=data,  # noqa: E731
                                       headers={**h, "Content-Type": "application/octet-stream"})
    assert put(0, first).json()["received"] == len(first)
    r = put(5, first)
    assert r.status_code == 409 and r.json()["detail"]["received"] == len(first)
    assert put(0, first).json()["received"] == len(first)  # lost response → client re-sends the same chunk
    # completing too early is refused
    assert client.post(f"/api/v1/scans/{scan_id}/complete", headers=h).status_code == 409
    state = client.get(f"/api/v1/scans/{scan_id}/upload", headers=h).json()
    resume = {f["name"]: f["received"] for f in state["files"]}
    assert resume["video.mp4"] == len(first)
    off = resume["video.mp4"]
    while off < len(video):
        off = put(off, video[off:off + CHUNK]).json()["received"]
    for name in ("frames.jsonl", "depth.zip", "manifest.json"):
        _upload(client, h, scan_id, folder, name)
    r = client.post(f"/api/v1/scans/{scan_id}/complete", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "queued", r.text

    assert drain_jobs() >= 1
    scan = client.get(f"/api/v1/scans/{scan_id}", headers=h).json()
    assert scan["status"] == "review", scan
    assert scan["quality"]["reconstruction"]["method"] == "lidar"
    assert scan["quality"]["scale"]["source"] == "lidar"
    twin_id = scan["twin_id"]
    twin = client.get(f"/api/v1/twins/{twin_id}", headers=h).json()
    assert twin["status"] == "review"
    room = twin["dimension_report"]["rooms"][0]
    W, D, H = truth["room"]
    dims = sorted([room["length"]["value"], room["width"]["value"]])
    assert abs(dims[1] - max(W, D)) / max(W, D) < 0.02           # ±2 % (PRD target with good scale)
    assert abs(dims[0] - min(W, D)) / min(W, D) < 0.02
    assert abs(room["height"]["value"] - H) < 0.06
    assert "points" in twin["asset_urls"] and "splat_web" in twin["asset_urls"]
    _check_pipeline_lab(client, headers, scan, twin_id, H)

    objs = client.get(f"/api/v1/twins/{twin_id}/objects", headers=h).json()
    tables = [o for o in objs if o["category"] == "table"]
    assert len(tables) == 2
    for t in tables:
        w, d, _ = sorted(t["size"][:2], reverse=True) + [t["size"][2]]
        assert abs(w - 1.2) < 0.05 and abs(d - 0.7) < 0.05 and abs(t["size"][2] - 0.75) < 0.05  # ±5 cm
    assert any(o["category"] == "counter" for o in objs)

    # review: correct a class (becomes training data), confirm everything, fix the scale with a tape measure
    chair = next(o for o in objs if o["category"] == "chair")
    r = client.patch(f"/api/v1/twins/{twin_id}/objects/{chair['id']}", json={"category": "stool", "library_id":
                     "cafe.bar_stool"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "confirmed"
    samples = client.get("/api/v1/training-samples", headers=headers["admin"]).json()
    assert any(s["kind"] == "class" for s in samples["samples"])
    before = client.get(f"/api/v1/twins/{twin_id}", headers=h).json()["dimension_report"]["rooms"][0]["length"]["value"]
    r = client.post(f"/api/v1/twins/{twin_id}/scale", json={"p1": [0, 0, 0], "p2": [1.0, 0, 0], "true_length_m": 1.01},
                    headers=h)
    assert r.status_code == 200 and r.json()["scale_source"] == "reference_distance"
    after = r.json()["dimension_report"]["rooms"][0]["length"]["value"]
    assert abs(after / before - 1.01) < 1e-3
    assert client.post(f"/api/v1/twins/{twin_id}/scale", json={"p1": [0, 0, 0], "p2": [1, 0, 0], "true_length_m": 3},
                       headers=h).status_code == 422  # implausible factor is refused

    r = client.post(f"/api/v1/twins/{twin_id}/publish", headers=h)
    assert r.status_code == 200
    baseline = client.get(f"/api/v1/options/{r.json()['baseline_option_id']}", headers=h).json()
    assert baseline["is_baseline"] and len(baseline["layout"]["objects"]) == len(objs)
    assert client.post(f"/api/v1/twins/{twin_id}/publish", headers=h).status_code == 409

    # privacy: the raw capture can be deleted while the reviewed twin stays
    assert client.delete(f"/api/v1/scans/{scan_id}", headers=headers["manager"]).status_code == 204
    scan = client.get(f"/api/v1/scans/{scan_id}", headers=h).json()
    assert scan["data_deleted_at"] is not None
    assert client.post(f"/api/v1/scans/{scan_id}/retry", headers=h).status_code == 409
    assert client.get(f"/api/v1/twins/{twin_id}", headers=h).json()["status"] == "published"


LAB_STAGES = ["ingest", "keyframes", "masking", "reconstruction", "fusion", "scale", "structure", "objects", "assets",
              "review"]


def _check_pipeline_lab(client, headers, scan: dict, twin_id: str, ceiling: float) -> None:
    """The Pipeline Lab of the finished AR capture: ten stages, their artifacts (fetched through the signed relative
    URLs) and a verdict that matches the quality report."""
    lab = client.get(f"/api/v1/scans/{scan['id']}/lab", headers=headers["viewer"]).json()
    assert [s["name"] for s in lab["stages"]] == LAB_STAGES
    by = {s["name"]: s for s in lab["stages"]}
    models = lab["capabilities"]["face_blur"] or lab["capabilities"]["person_detector"]
    for name, st in by.items():
        assert st["status"] == ("skipped" if name == "masking" and not models else "done"), (name, st)
        assert st["title"] and st["started_at"] and st["duration_s"] is not None and st["summary"], (name, st)

    def arts(stage: str) -> dict[str, dict]:
        return {a["key"].rsplit("/", 1)[-1]: a for a in by[stage]["artifacts"]}

    for st in lab["stages"]:
        for a in st["artifacts"]:
            assert a["url"].startswith(f"/api/v1/files/scans/{scan['id']}/lab/{st['name']}/") and "&sig=" in a["url"]
    assert client.get(arts("ingest")["input.json"]["url"]).json()["poses"] is True
    rec = arts("reconstruction")
    traj = client.get(rec["trajectory.json"]["url"]).json()
    assert traj["frame"] == "plan" and traj["method"] == "lidar"
    assert len(traj["cameras"]) == rec["trajectory.json"]["count"] > 10
    assert all(1.2 < c["p"][2] < 1.6 for c in traj["cameras"])  # eye height 1.4 m above the floor
    assert sum(1 for k in rec if k.startswith("depth_")) == 4
    cloud = arts("fusion")["cloud.ply"]
    assert cloud["kind"] == "points" and 10_000 < cloud["count"] <= 150_000 and cloud["frame"] == "plan"
    assert client.get(cloud["url"]).content.startswith(b"ply\nformat binary_little_endian 1.0\n")
    chart = client.get(arts("scale")["floor_histogram.json"]["url"]).json()
    assert chart["type"] == "histogram" and chart["bin_m"] == 0.02 and chart["values"]
    assert chart["marks"]["floor"] == 0 and abs(chart["marks"]["ceiling"] - ceiling) < 0.1
    assert by["scale"]["metrics"]["source"] == "lidar" and "facts.json" in arts("scale")
    plan = client.get(arts("structure")["plan.json"]["url"]).json()
    assert len(plan["outline"]) >= 4 and len(plan["walls"]) >= 4 and plan["openings"]
    assert all(op["a"] and op["b"] for op in plan["openings"])
    top = arts("structure")["topdown.jpg"]
    assert top["kind"] == "image" and 300 < top["width"] <= 1400 and top["m_per_px"] == 0.02
    assert arts("objects")["objects.json"]["count"] == scan["quality"]["objects"]
    assert "topdown.jpg" in arts("objects")
    sizes = client.get(arts("assets")["sizes.json"]["url"]).json()
    assert {f["asset"] for f in sizes["files"]} >= {"points", "splat_web"}
    report = client.get(arts("review")["report.json"]["url"]).json()
    v = lab["verdict"]
    assert report["verdict"] == v and report["score"] == scan["quality"]["score"]
    assert v["level"] in ("works", "partial") and v["headline"] and v["reasons"] and v["next_steps"]
    assert v["score"] == scan["quality"]["score"] and scan["lab_verdict"]["level"] == v["level"]
    assert lab["twin_id"] == twin_id and lab["job"]["status"] == "done" and lab["input"]["kind"] == "phone_capture"
    if not models:  # privacy: nothing that may show a person was stored without the face/person models
        assert not any(a["kind"] == "image" for n in ("ingest", "keyframes", "masking") for a in by[n]["artifacts"])
        assert "matches.jpg" not in rec
        assert any("Previews hidden" in n for n in by["ingest"]["notes"] + by["keyframes"]["notes"])


def test_checksum_mismatch_restarts_file(client, headers, space, bundle):
    folder, _ = bundle
    h = headers["technician"]
    files = _decl(folder)
    for f in files:
        if f["name"] == "manifest.json":
            f["sha256"] = "0" * 64
    manifest = json.loads((folder / "manifest.json").read_text())
    scan_id = client.post(f"/api/v1/spaces/{space['id']}/scans", json={
        "kind": "phone_capture", "owner_consent": True, "files": files, "manifest": manifest}, headers=h).json()["scan"]["id"]
    for name in ("video.mp4", "frames.jsonl", "depth.zip", "manifest.json"):
        _upload(client, h, scan_id, folder, name)
    r = client.post(f"/api/v1/scans/{scan_id}/complete", headers=h)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "checksum_mismatch"
    state = {f["name"]: f["received"] for f in client.get(f"/api/v1/scans/{scan_id}/upload", headers=h).json()["files"]}
    assert state["manifest.json"] == 0 and state["video.mp4"] > 0


def test_plain_video_without_poses_fails_cleanly(client, headers, space, bundle):
    """A plain video (no device poses) either becomes a twin through image-only reconstruction or stops with an
    actionable message; either way the Pipeline Lab explains the outcome. (The fixture moves too fast for
    structure-from-motion, so both outcomes are legitimate here.)"""
    folder, _ = bundle
    h = headers["technician"]
    data = (folder / "video.mp4").read_bytes()
    scan_id = client.post(f"/api/v1/spaces/{space['id']}/scans", json={
        "kind": "video_upload", "owner_consent": True, "files": [{"name": "video.mp4", "size": len(data)}]},
        headers=h).json()["scan"]["id"]
    _upload(client, h, scan_id, folder, "video.mp4")
    assert client.post(f"/api/v1/scans/{scan_id}/complete", headers=h).status_code == 200
    drain_jobs()
    scan = client.get(f"/api/v1/scans/{scan_id}", headers=h).json()
    lab = client.get(f"/api/v1/scans/{scan_id}/lab", headers=h).json()
    by = {s["name"]: s for s in lab["stages"]}
    assert [s["name"] for s in lab["stages"]] == LAB_STAGES
    assert by["ingest"]["status"] == "done" and by["ingest"]["summary"].startswith("Video 480×360")
    assert any("No device poses" in n for n in by["ingest"]["notes"])
    assert all(s["status"] not in ("pending", "running") for s in lab["stages"])
    v = lab["verdict"]
    assert v is not None and scan["lab_verdict"]["level"] == v["level"]
    if scan["status"] == "failed":
        assert scan["error"] and v["level"] == "failed" and v["headline"] and v["next_steps"]
        assert any(s.startswith("Walk slowly around the room twice") for s in v["next_steps"])
        assert sum(1 for s in lab["stages"] if s["status"] == "failed") == 1
    else:
        assert scan["status"] == "review" and v["level"] in ("works", "partial")
        assert scan["quality"]["reconstruction"]["method"] not in ("lidar", "stereo")  # no device poses to use


def test_image_only_reconstruction_gets_a_prior_scale_and_a_full_lab(client, headers, space, bundle, monkeypatch):
    """What the pipeline does with a structure-from-motion style result (arbitrary frame, unknown scale, method
    sfm_cpu): it levels the model with the cameras, scales it with the camera-height prior from the capture hints,
    and the Lab, quality report and verdict say so. The reconstruction is the AR one re-expressed in a random
    similarity frame, so the expected room is known."""
    import dataclasses

    from app.pipeline import run
    from app.pipeline.geometry3d import rotation_from_euler

    real = run.reconstruct

    def sfm_like(kfs, bundle_, masks, work, progress=None):
        rec = real(kfs, bundle_, masks, work, progress)
        s, R, t = 0.9, rotation_from_euler(0.4, -0.7, 1.1), np.array([3.0, -1.0, 2.0])
        views = []
        for v in rec.views:
            T = v.T_wc.copy()
            T[:3, :3] = R @ T[:3, :3]
            T[:3, 3] = s * (R @ T[:3, 3]) + t
            views.append(dataclasses.replace(v, T_wc=T, depth=v.depth * s))
        return dataclasses.replace(rec, views=views, method="sfm_cpu", world="arbitrary", metric=False,
                                   scale_source="unknown", diagnostics={"registered": len(views), "total": len(kfs),
                                                                        "prescale": 1.0, "fallback_errors": []})

    monkeypatch.setattr(run, "reconstruct", sfm_like)
    folder, truth = bundle
    h = headers["technician"]
    manifest = json.loads((folder / "manifest.json").read_text())
    r = client.post(f"/api/v1/spaces/{space['id']}/scans",
                    json={"kind": "phone_capture", "owner_consent": True, "files": _decl(folder), "manifest": manifest,
                          "capture_hints": {"camera_height_m": 1.4}}, headers=h)
    assert r.status_code == 201, r.text
    scan_id = r.json()["scan"]["id"]
    for name in ("video.mp4", "frames.jsonl", "depth.zip", "manifest.json"):
        _upload(client, h, scan_id, folder, name)
    assert client.post(f"/api/v1/scans/{scan_id}/complete", headers=h).status_code == 200
    drain_jobs()
    scan = client.get(f"/api/v1/scans/{scan_id}", headers=h).json()
    assert scan["status"] == "review", scan
    q = scan["quality"]
    assert q["reconstruction"]["method"] == "sfm_cpu" and q["scale"]["source"] == "prior"
    assert abs(q["scale"]["factor"] - 1 / 0.9) < 0.03  # the camera-height hint (1.4 m, the true eye height) wins
    assert {"scale", "no_depth"} <= {w["code"] for w in q["warnings"]}
    room = client.get(f"/api/v1/twins/{scan['twin_id']}", headers=h).json()["dimension_report"]["rooms"][0]
    W, D, H = truth["room"]
    dims = sorted([room["length"]["value"], room["width"]["value"]])
    assert abs(dims[1] - max(W, D)) / max(W, D) < 0.03 and abs(dims[0] - min(W, D)) / min(W, D) < 0.03
    assert room["length"]["verify"]  # a prior scale is always flagged for verification
    objs = client.get(f"/api/v1/twins/{scan['twin_id']}/objects", headers=h).json()
    assert len([o for o in objs if o["category"] == "table"]) == 2
    lab = client.get(f"/api/v1/scans/{scan_id}/lab", headers=h).json()
    by = {s["name"]: s for s in lab["stages"]}
    assert "structure-from-motion" in by["reconstruction"]["summary"] and by["reconstruction"]["verdict"] == "ok"
    assert by["scale"]["metrics"]["source"] == "prior" and "1.40 m" in by["scale"]["summary"]
    traj_art = next(a for a in by["reconstruction"]["artifacts"] if a["kind"] == "trajectory")
    traj = client.get(traj_art["url"]).json()
    assert traj["frame"] == "plan" and all(1.3 < c["p"][2] < 1.5 for c in traj["cameras"])  # levelled and scaled
    v = lab["verdict"]
    assert v["level"] in ("works", "partial") and any("CPU" in r for r in v["reasons"])
    assert any("tape-measured" in s for s in v["next_steps"])
