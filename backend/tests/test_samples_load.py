"""Loading real sample data: spaces, scans and cameras made idempotently, the finish step (ground-truth check and
publishing), the samples/models API and its permissions, and the CLI.

Everything runs on tiny fake samples added to the catalog: a textured 6 s walkthrough video with a matching ground
truth, and a short CCTV clip. Their files are placed in the sample cache with the catalog's size and checksum, so no
test touches the network. Jobs are run one by one (never ``drain_jobs``), and every job a test leaves queued is
cancelled so other tests do not process it.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import Job, Scan, Space, Twin, TwinObject
from app.samples import catalog, fetch, load, presets
from app.samples.catalog import RemoteFile, Sample

API = "/api/v1"
TS0 = 1305031910.0
N_FRAMES, FPS = 60, 10.0
STAMPS = [round(TS0 + k / FPS, 6) for k in range(N_FRAMES)]
NEVER = ("http://127.0.0.1:9/never-downloaded",)
GT_NAME = "fake-groundtruth.txt"
WALK, PHOTOS, CCTV = "test-walk-video", "test-walk-photos", "test-cctv"


def _gt_positions() -> np.ndarray:
    a = np.linspace(0, 2 * np.pi, N_FRAMES, endpoint=False)
    return np.c_[1.5 * np.cos(a), 1.5 * np.sin(a), 1.4 + 0.05 * np.sin(3 * a)]


def _remote(path: Path) -> RemoteFile:
    data = path.read_bytes()
    return RemoteFile(path.name, NEVER, len(data), hashlib.sha256(data).hexdigest())


def _write_walk(path: Path) -> None:
    """640x480 at 10 fps: a window panning over a smooth random texture (sharp, with steady motion)."""
    import cv2

    rng = np.random.default_rng(3)
    tex = cv2.GaussianBlur(rng.integers(0, 255, (900, 1700, 3), dtype=np.uint8), (0, 0), 2.0)
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), FPS, (640, 480))
    for k in range(N_FRAMES):
        x, y = 12 * k, 2 * k
        vw.write(np.ascontiguousarray(tex[y:y + 480, x:x + 640]))
    vw.release()


def _write_cctv(path: Path) -> None:
    import cv2

    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (320, 240))
    for k in range(30):
        img = np.full((240, 320, 3), 90, np.uint8)
        cv2.rectangle(img, (20 + 6 * k, 120), (50 + 6 * k, 200), (200, 180, 160), -1)
        vw.write(img)
    vw.release()


@pytest.fixture(scope="module")
def fake_media(client) -> dict[str, RemoteFile]:
    """The fake samples' files, put in the sample cache under the names and sizes the fake catalog declares."""
    root = fetch.samples_root()
    walk = root / WALK / "fake-walk.avi"
    walk.parent.mkdir(parents=True, exist_ok=True)
    _write_walk(walk)
    gt = root / WALK / GT_NAME
    lines = ["# timestamp tx ty tz qx qy qz qw"]
    lines += [f"{t:.6f} {p[0]:.6f} {p[1]:.6f} {p[2]:.6f} 0 0 0 1" for t, p in zip(STAMPS, _gt_positions())]
    gt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    clip = root / CCTV / "fake-cctv.mp4"
    clip.parent.mkdir(parents=True, exist_ok=True)
    _write_cctv(clip)
    return {"walk": _remote(walk), "gt": _remote(gt), "cctv": _remote(clip)}


@pytest.fixture()
def fake_samples(monkeypatch, fake_media):
    common = dict(licence="CC-BY-4.0", licence_url=catalog.CC_BY_4_URL, attribution="Test footage, CC BY 4.0",
                  source_url="https://example.org/test-samples")
    samples = [
        Sample(id=WALK, title="Test walkthrough video", kind="video", description="test", scan_kind="video_upload",
               files=(fake_media["walk"], fake_media["gt"]), space_name="Test sample office", **common),
        Sample(id=PHOTOS, title="Test walkthrough photos", kind="photos", description="test", scan_kind="photo_set",
               files=(), uses=(WALK,), params={"n_photos": 5}, space_name="Test sample office", **common),
        Sample(id=CCTV, title="Test CCTV camera", kind="cctv", description="test", files=(fake_media["cctv"],),
               space_name="Test CCTV room", **common),
    ]
    for s in samples:
        monkeypatch.setitem(catalog.SAMPLES, s.id, s)
    gt = presets.GroundTruth(GT_NAME, lambda: list(STAMPS), dataset="test motion capture")
    monkeypatch.setitem(presets.GROUND_TRUTH, WALK, gt)
    monkeypatch.setitem(presets.GROUND_TRUTH, PHOTOS, gt)
    monkeypatch.setattr(presets, "PUBLISH_ONLY_IF_NONE", frozenset({PHOTOS}))
    monkeypatch.setitem(presets.PLANS, CCTV, presets.studio_layout)
    monkeypatch.setitem(presets.CAMERA_PRESETS, CCTV, presets.CameraPreset(
        image_size=(320, 240), image_points=((40, 230), (280, 230), (250, 120), (70, 120)),
        floor_points=((2.0, 1.0), (6.0, 1.0), (5.5, 3.5), (2.5, 3.5)), notes="test preset",
        settings={"fps_target": 2}))
    started = datetime.now(timezone.utc)
    yield {s.id: s for s in samples}
    with SessionLocal() as db:  # leave nothing queued for other tests' drain_jobs(), and cancel those scans
        cancelled = set()
        for job in db.scalars(select(Job).where(Job.status.in_(("queued", "running")))):
            created = job.created_at if job.created_at.tzinfo else job.created_at.replace(tzinfo=timezone.utc)
            if created >= started:
                job.status = "cancelled"
                cancelled.add(job.id)
        for scan in db.scalars(select(Scan).where(Scan.status.in_(("queued", "processing")))):
            if (scan.quality or {}).get("job_id") in cancelled:
                scan.status = "cancelled"
        db.commit()


def run_job(job_id: str) -> Job:
    from app.jobs.queue import claim_specific, execute

    assert claim_specific(job_id, "test"), f"job {job_id} is not queued"
    execute(job_id)
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        db.expunge(job)
        return job


def load_via_api(client, hdr, sample_id: str, **body) -> dict:
    r = client.post(f"{API}/samples/{sample_id}/load", json=body or None, headers=hdr)
    assert r.status_code == 202, r.text
    job = run_job(r.json()["job_id"])
    assert job.status == "done", job.error
    assert (job.stage, job.message, job.progress) == ("create", "Loaded", 1.0)  # the UI shows the final stage
    return job.result


def state(client, hdr, sample_id: str) -> dict:
    r = client.get(f"{API}/samples", headers=hdr)
    assert r.status_code == 200, r.text
    return next(s for s in r.json() if s["id"] == sample_id)


# ------------------------------------------------------------------------------------------- API and permissions
def test_samples_and_models_api_permissions(client, headers, fake_samples):
    r = client.get(f"{API}/samples", headers=headers["viewer"])
    assert r.status_code == 200, r.text
    items = {s["id"]: s for s in r.json()}
    assert set(catalog.SAMPLES) <= set(items) and "tum-office-rgbd" in items
    assert items["tum-office-rgbd"]["recommended"] and items["tum-office-rgbd"]["size_mb"] > 700
    for s in items.values():
        assert s["status"] in ("not_fetched", "fetched", "loading", "loaded", "failed")
        assert s["licence"] and s["attribution"] and s["source_url"].startswith("https://")
    assert items[CCTV]["status"] == "fetched" and items[CCTV]["download_mb"] == 0
    assert client.get(f"{API}/samples").status_code == 401

    for role in ("viewer", "planner", "technician"):
        assert client.post(f"{API}/samples/{CCTV}/load", headers=headers[role]).status_code == 403
    assert client.post(f"{API}/samples/nope/load", headers=headers["manager"]).status_code == 404

    r = client.get(f"{API}/system/models", headers=headers["viewer"])
    assert r.status_code == 200
    models = {m["id"]: m for m in r.json()}
    assert set(models) == set(catalog.MODELS)
    assert models["yolox-s"]["licence"] == "Apache-2.0" and models["yolox-s"]["size_mb"] == pytest.approx(35.9)
    assert all(m["installed"] is False for m in models.values())  # the test data dir has no models
    assert client.post(f"{API}/system/models/yunet/download", headers=headers["manager"]).status_code == 403
    assert client.post(f"{API}/system/models/nope/download", headers=headers["admin"]).status_code == 404


def test_loading_and_failed_states(client, headers, fake_samples, monkeypatch):
    hdr = headers["manager"]
    r = client.post(f"{API}/samples/{CCTV}/load", headers=hdr)
    assert r.status_code == 202
    job_id = r.json()["job_id"]
    st = state(client, hdr, CCTV)
    assert st["status"] == "loading" and st["job_id"] == job_id
    # a second click while it is queued returns the same job
    assert client.post(f"{API}/samples/{CCTV}/load", headers=hdr).json()["job_id"] == job_id
    with SessionLocal() as db:
        db.get(Job, job_id).status = "cancelled"
        db.commit()

    def broken(*args, **kwargs):
        raise fetch.FetchError("could not download fake-walk.avi: connection refused")

    monkeypatch.setattr(fetch, "fetch_sample", broken)
    r = client.post(f"{API}/samples/{WALK}/load", headers=hdr)
    job_id = r.json()["job_id"]
    assert run_job(job_id).status == "queued"  # a failed download is retried once
    assert run_job(job_id).status == "failed"
    st = state(client, hdr, WALK)
    assert st["status"] == "failed" and "connection refused" in st["error"] and st["job_id"] == job_id


# ------------------------------------------------------------------------------------------- camera samples
def test_cctv_sample_makes_a_calibrated_looping_camera_idempotently(client, headers, fake_samples):
    hdr = headers["manager"]
    res = load_via_api(client, hdr, CCTV)
    space_id, cam_id = res["space_id"], res["camera_id"]
    assert res["space_created"] and res["camera_created"] and res["calibrated"] and res["still"]

    space = client.get(f"{API}/spaces/{space_id}", headers=hdr).json()
    assert space["name"] == "Test CCTV room" and space["type"] == "office"
    sample_settings = space["settings"]["sample"]
    assert sample_settings["attribution"] == "Test footage, CC BY 4.0" and sample_settings["approximate_plan"]
    assert sample_settings["loaded"][CCTV]["camera_id"] == cam_id

    twins = client.get(f"{API}/spaces/{space_id}/twins", headers=hdr).json()
    assert len(twins) == 1 and twins[0]["status"] == "published" and twins[0]["id"] == res["twin_id"]

    cams = client.get(f"{API}/spaces/{space_id}/cameras", headers=hdr).json()
    assert len(cams) == 1
    cam = cams[0]
    assert cam["source"] == "file" and cam["status"] == "calibrated" and cam["image_size"] == [320, 240]
    assert cam["stream"]["enabled"] and cam["stream"]["has_file"] and cam["stream"]["settings"]["fps_target"] == 2
    calib = cam["calibration"]
    assert calib["preset"] == CCTV and calib["method"] == "manual" and calib["approximate"]
    assert calib["quality"] == "good" and len(calib["image_points"]) == 4 and calib["image_size"] == [320, 240]
    assert cam["coverage"]  # projected field of view on the plan
    assert client.get(f"{API}/cameras/{cam_id}/still", headers=hdr).status_code == 200
    st = state(client, hdr, CCTV)
    assert st["status"] == "loaded" and st["camera_id"] == cam_id and st["camera_calibrated"]
    assert st["space_id"] == space_id

    # loading again reuses everything
    again = load_via_api(client, hdr, CCTV)
    assert (again["space_id"], again["camera_id"]) == (space_id, cam_id) and not again["camera_created"]
    assert len(client.get(f"{API}/spaces/{space_id}/cameras", headers=hdr).json()) == 1
    assert len(client.get(f"{API}/spaces/{space_id}/twins", headers=hdr).json()) == 1

    # a calibration made by hand is never replaced by the preset
    manual = {"image_points": [[10, 230], [300, 230], [280, 100], [40, 100]],
              "floor_points": [[1, 1], [7, 1], [6.5, 4], [1.5, 4]], "image_size": [320, 240]}
    assert client.post(f"{API}/cameras/{cam_id}/calibrate/manual", json=manual, headers=hdr).status_code == 200
    load_via_api(client, hdr, CCTV)
    calib = client.get(f"{API}/cameras/{cam_id}", headers=hdr).json()["calibration"]
    assert "preset" not in calib and calib["image_points"][0] == [10, 230]

    # a deleted camera comes back; the stopped stream is started again
    assert client.delete(f"{API}/cameras/{cam_id}", headers=hdr).status_code == 204
    back = load_via_api(client, hdr, CCTV)
    assert back["camera_created"] and back["camera_id"] != cam_id and back["space_id"] == space_id

    # another organisation gets its own space; ours is untouched
    other = load_via_api(client, headers["outsider"], CCTV)
    assert other["space_id"] != space_id and other["space_created"]
    assert state(client, headers["outsider"], CCTV)["space_id"] == other["space_id"]
    assert state(client, hdr, CCTV)["camera_id"] == back["camera_id"]
    assert client.get(f"{API}/spaces/{other['space_id']}", headers=hdr).status_code == 404


# ------------------------------------------------------------------------------------------- scan samples
def test_scan_samples_are_uploaded_like_a_browser_upload(client, headers, fake_samples):
    hdr = headers["manager"]
    res = load_via_api(client, hdr, WALK, publish=False)
    assert res["action"] == "created" and res["space_created"]
    scan_id = res["scan_id"]
    scan = client.get(f"{API}/scans/{scan_id}", headers=hdr).json()
    assert scan["kind"] == "video_upload" and scan["status"] == "queued"
    q = scan["quality"]
    assert q["video"]["width"] == 640 and q["video"]["frames"] == N_FRAMES and q["job_id"] == res["scan_job_id"]
    with SessionLocal() as db:
        row = db.get(Scan, scan_id)
        assert [f["name"] for f in row.files] == ["video.mp4"] and row.files[0]["key"] == f"scans/{scan_id}/raw/video.mp4"
        assert row.owner_consent and row.manifest["capture_hints"] == {"source": "sample"}
        assert row.manifest["sample"]["id"] == WALK and row.manifest["ground_truth"]["timestamps"] == STAMPS
        job = db.get(Job, res["scan_job_id"])
        assert job.kind == "scan.process" and job.status == "queued" and job.payload == {"scan_id": scan_id}
        assert job.org_id == db.get(Space, row.space_id).org_id and job.space_id == row.space_id
        finish = db.get(Job, res["finish_job_id"])
        assert finish.kind == "samples.load" and finish.priority > job.priority
        assert finish.payload["step"] == "finish" and finish.payload["scan_id"] == scan_id
    from app.storage import get_storage

    assert get_storage().exists(f"scans/{scan_id}/raw/video.mp4")
    lab = client.get(f"{API}/scans/{scan_id}/lab", headers=hdr).json()
    assert lab["input"]["sample"]["attribution"] == "Test footage, CC BY 4.0"

    # loading again keeps the scan (and its queued jobs)
    again = load_via_api(client, hdr, WALK, publish=False)
    assert again["action"] == "kept" and again["scan_id"] == scan_id
    assert again["finish_job_id"] == res["finish_job_id"]
    with SessionLocal() as db:
        n_jobs = sum(1 for j in db.scalars(select(Job).where(Job.kind == "scan.process"))
                     if j.payload.get("scan_id") == scan_id)
        assert n_jobs == 1

    # photos cut from the same walkthrough go to the same space, with EXIF focal length and their timestamps
    photos = load_via_api(client, hdr, PHOTOS, publish=False)
    assert photos["space_id"] == res["space_id"] and not photos["space_created"]
    pscan = client.get(f"{API}/scans/{photos['scan_id']}", headers=hdr).json()
    assert pscan["kind"] == "photo_set" and len(pscan["quality"]["photos"]) == 5
    assert all(p["width"] == 640 and p["f35"] == 28.0 for p in pscan["quality"]["photos"])
    with SessionLocal() as db:
        stamps = db.get(Scan, photos["scan_id"]).manifest["ground_truth"]["timestamps"]
        assert len(stamps) == 5 and all(t in STAMPS for t in stamps) and stamps == sorted(stamps)

    # a failed scan is retried on the same raw files
    with SessionLocal() as db:
        row = db.get(Scan, scan_id)
        row.status, row.error = "failed", "no reconstruction method"
        db.commit()
    retried = load_via_api(client, hdr, WALK, publish=False)
    assert retried["action"] == "retried" and retried["scan_id"] == scan_id
    assert retried["scan_job_id"] != res["scan_job_id"]
    scan = client.get(f"{API}/scans/{scan_id}", headers=hdr).json()
    assert scan["status"] == "queued" and scan["error"] is None
    st = state(client, hdr, WALK)
    assert st["status"] == "loaded" and st["scan_id"] == scan_id and st["scan_status"] == "queued"

    # a scan whose job was cancelled from the jobs list (no failure hook runs) does not stay queued forever
    with SessionLocal() as db:
        db.get(Job, retried["scan_job_id"]).status = "cancelled"
        db.commit()
    healed = load_via_api(client, hdr, WALK, publish=False)
    assert healed["action"] == "retried" and healed["scan_job_id"] != retried["scan_job_id"]


def _fake_processing(scan_id: str, positions: np.ndarray, frames: list[int], level: str = "partial") -> str:
    """What a processed scan leaves behind: a twin in review with pending furniture and a Lab index whose
    reconstruction stage has a camera path (plan frame, metres)."""
    from app.storage import get_storage

    key = f"scans/{scan_id}/lab/reconstruction/trajectory.json"
    cams = [{"i": i, "t": i / FPS, "p": [round(float(v), 5) for v in p], "d": [0, 1, 0]}
            for i, p in zip(frames, positions)]
    get_storage().put_bytes(key, json.dumps({"cameras": cams, "method": "sfm_cpu", "frame": "plan", "up": "z",
                                             "units": "m"}).encode(), "application/json")
    from app.services.twins import next_twin_version

    with SessionLocal() as db:
        scan = db.get(Scan, scan_id)
        twin = Twin(space_id=scan.space_id, version=next_twin_version(db, scan.space_id), status="review",
                    source="scan", layout={}, assets={})
        db.add(twin)
        db.flush()
        for k in range(2):
            db.add(TwinObject(twin_id=twin.id, object_key=f"o{k}", category="table", pose={"x": 1.0 + k, "y": 1.0},
                              size=[1.0, 0.8, 0.75], status="pending"))
        stage = {"name": "reconstruction", "title": "Finding camera positions & depth", "status": "done",
                 "notes": [], "metrics": {}, "artifacts": [{"kind": "trajectory", "key": key, "label": "Camera path"}]}
        verdict = {"level": level, "headline": "Partly there", "score": 70,
                   "reasons": ["3D twin built from 20 keyframes with CPU structure from motion",
                               "Real-world scale from the camera-height prior"], "next_steps": []}
        scan.twin_id = twin.id
        scan.status = "review"
        scan.quality = {**(scan.quality or {}), "lab": {"version": 1, "stages": [stage], "verdict": verdict}}
        db.commit()
        return twin.id


def test_finish_step_checks_ground_truth_and_publishes(client, headers, fake_samples):
    hdr = headers["manager"]
    res = load_via_api(client, hdr, WALK)  # publish defaults to true in the API
    scan_id = res["scan_id"]
    # the "reconstruction": 5 % too large, rotated and shifted, 1 cm noise, every third frame
    rng = np.random.default_rng(5)
    frames = list(range(0, N_FRAMES, 3))
    gt = _gt_positions()[frames]
    c, s = np.cos(0.7), np.sin(0.7)
    R = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1.0]])
    est = 1.05 * gt @ R.T + [3.0, -2.0, 0.1] + rng.normal(0, 0.01, gt.shape)
    twin_id = _fake_processing(scan_id, est, frames)

    finish = run_job(res["finish_job_id"])
    assert finish.status == "done", finish.error
    out = finish.result
    assert out["published"] and out["twin_id"] == twin_id and out["scan_status"] == "review"
    gt_res = out["ground_truth"]
    assert gt_res["frames"] == len(frames) and gt_res["ate_rmse_m"] < 0.03
    assert gt_res["scale_error_pct"] == pytest.approx(5.0, abs=1.0)

    scan = client.get(f"{API}/scans/{scan_id}", headers=hdr).json()
    stored = scan["quality"]["ground_truth"]
    assert {"ate_rmse_m", "ate_median_m", "scale_error_pct", "frames"} <= set(stored)
    lab = client.get(f"{API}/scans/{scan_id}/lab", headers=hdr).json()
    reasons = lab["verdict"]["reasons"]
    assert reasons[1].startswith("Camera path within") and "5 % too large" in reasons[1]
    recon = next(st for st in lab["stages"] if st["name"] == "reconstruction")
    assert any(n.startswith("Ground-truth check:") for n in recon["notes"])

    twin = client.get(f"{API}/twins/{twin_id}", headers=hdr).json()
    assert twin["status"] == "published"
    objs = client.get(f"{API}/twins/{twin_id}/objects", headers=hdr).json()
    assert objs and all(o["status"] == "confirmed" for o in objs)
    st = state(client, hdr, WALK)
    assert st["published"] and st["twin_id"] == twin_id and st["lab_verdict"] == "partial"

    # the finish step is idempotent: running it again keeps one ground-truth reason
    with SessionLocal() as db:
        from app.jobs.queue import enqueue

        again = enqueue(db, "samples.load", {**finish.payload}, priority=load.FINISH_PRIORITY,
                        org_id=finish.org_id).id
    assert run_job(again).status == "done"
    reasons = client.get(f"{API}/scans/{scan_id}/lab", headers=hdr).json()["verdict"]["reasons"]
    assert sum(r.startswith("Camera path within") for r in reasons) == 1

    # the photo twin does not replace the published video twin (PUBLISH_ONLY_IF_NONE)
    photos = load_via_api(client, hdr, PHOTOS)
    ptwin = _fake_processing(photos["scan_id"], est[:5], [0, 1, 2, 3, 4])
    pout = run_job(photos["finish_job_id"]).result
    assert not pout["published"] and "publish_skipped" in pout
    assert client.get(f"{API}/twins/{ptwin}", headers=hdr).json()["status"] == "review"


def test_finish_step_steps_aside_while_the_scan_waits_in_the_queue(client, headers, fake_samples, monkeypatch):
    monkeypatch.setattr(load, "QUEUED_GRACE_S", 0.0)
    monkeypatch.setattr(load, "FINISH_POLL_S", 0.01)
    with SessionLocal() as db:  # whatever earlier tests left: this scan has to be processed (again)
        for scan in db.scalars(select(Scan)):
            if ((scan.manifest or {}).get("sample") or {}).get("id") == WALK:
                scan.status = "failed"
        db.commit()
    res = load_via_api(client, headers["manager"], WALK, publish=False)
    assert res["action"] in ("retried", "created")
    with SessionLocal() as db:
        assert db.get(Job, res["scan_job_id"]).status == "queued"
    finish = run_job(res["finish_job_id"])
    assert finish.status == "done" and finish.result["deferred"]
    with SessionLocal() as db:
        nxt = db.get(Job, finish.result["next_job_id"])
        assert nxt.status == "queued" and nxt.priority == load.FINISH_PRIORITY
        assert nxt.payload["step"] == "finish" and nxt.payload["deferrals"] == 1


# ------------------------------------------------------------------------------------------- models
def test_model_download_job(client, headers, monkeypatch):
    from app.pipeline.licenses import REGISTER

    data = b"\x08\x01" * 5000
    model = catalog.ModelFile(id="test-model", title="Test model", purpose="tests",
                              file=RemoteFile("test_model.onnx", NEVER, len(data), hashlib.sha256(data).hexdigest()),
                              licence="MIT", licence_url=catalog.MIT_URL, source_url="https://example.org/model",
                              attribution="test")
    monkeypatch.setitem(catalog.MODELS, model.id, model)
    monkeypatch.setitem(REGISTER, model.id, {"license": "MIT", "commercial": True})

    def fake_download(f, dest, *, progress=None, **kw):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        if progress:
            progress(len(data), len(data))
        return dest

    monkeypatch.setattr(fetch, "download", fake_download)
    r = client.post(f"{API}/system/models/test-model/download", headers=headers["admin"])
    assert r.status_code == 202
    job_id = r.json()["job_id"]
    assert client.post(f"{API}/system/models/test-model/download", headers=headers["admin"]).json()["job_id"] == job_id
    job = run_job(job_id)
    assert job.status == "done" and job.result["bytes"] == len(data)
    models = {m["id"]: m for m in client.get(f"{API}/system/models", headers=headers["viewer"]).json()}
    assert models["test-model"]["installed"] and models["test-model"]["job_status"] == "done"
    fetch.models_dir().joinpath("test_model.onnx").unlink()


# ------------------------------------------------------------------------------------------- CLI
def test_cli_load_with_wait(client, fake_samples, monkeypatch, capsys):
    from app.samples.__main__ import main

    def fake_process(ctx):  # a scan that stops at reconstruction, like a CPU box without SfM
        with SessionLocal() as db:
            scan = db.get(Scan, ctx.payload["scan_id"])
            scan.status, scan.error = "failed", "no reconstruction method is available (test)"
            db.commit()
        raise RuntimeError("no reconstruction method is available (test)")

    monkeypatch.setattr("app.pipeline.run.process_scan_job", fake_process)
    assert main(["load", WALK, "--org", "Test org", "--user", "manager@test.local", "--wait"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out[0]["sample_id"] == WALK and out[0]["result"]["status"] == "failed"
    assert out[0]["result"]["ground_truth"] is None
    assert main(["list", "--org", "Test org"]) == 0
    listing = capsys.readouterr().out
    assert WALK in listing and "yolox-s" in listing
    assert main(["load", "no-such-sample", "--org", "Test org"]) == 2
    assert main(["load", CCTV, "--org", "No such org"]) == 1
