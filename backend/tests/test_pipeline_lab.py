"""Pipeline Lab: the recorder (stages, artifacts, privacy gating) and GET /scans/{id}/lab for queued, processing,
failed and cancelled runs (the finished run is covered by tests/test_api_scan.py::test_full_scan_pipeline)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from tests.conftest import drain_jobs
from tests.test_photo_scan import create_photo_scan, upload_all

STAGE_NAMES = ["ingest", "keyframes", "masking", "reconstruction", "fusion", "scale", "structure", "objects", "assets",
               "review"]


class MemStore:
    """Storage stand-in that keeps objects in memory."""

    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> str:
        from app.storage import check_key

        self.data[check_key(key)] = data
        return key

    def delete_prefix(self, prefix: str) -> int:
        gone = [k for k in self.data if k.startswith(prefix)]
        for k in gone:
            del self.data[k]
        return len(gone)

    def size(self, key: str) -> int:
        return len(self.data[key])

    def presigned_url(self, key: str, ttl_s: int) -> None:
        return None


def _recorder(enabled: bool, **kw):
    from app.pipeline.lab import LabRecorder

    return LabRecorder("scan123", MemStore(), enabled, run_id="job1", persist=False, **kw)


def _textured(h: int = 240, w: int = 320) -> np.ndarray:
    return np.random.default_rng(1).integers(0, 255, (h, w, 3), dtype=np.uint8)


def test_index_starts_with_ten_pending_stages():
    lab = _recorder(False)
    idx = lab.snapshot()
    assert idx["version"] == 1 and idx["run_id"] == "job1" and idx["verdict"] is None
    assert [s["name"] for s in idx["stages"]] == STAGE_NAMES
    assert all(s["status"] == "pending" and s["title"] and s["artifacts"] == [] for s in idx["stages"])
    assert idx["stages"][0]["title"] == "Reading your capture" and idx["stages"][-1]["title"] == "Quality check"


def test_stage_lifecycle_and_failure():
    lab = _recorder(False)
    lab.begin()
    lab.stage_start("ingest")
    st = lab.stage("ingest")
    assert st["status"] == "running" and st["started_at"].endswith("Z")
    lab.stage_end("ingest", summary="6 photos", metrics={"photos": np.int64(6), "mp": np.float32(0.3)},
                  verdict="ok", notes=["a note", "a note"])
    st = lab.stage("ingest")
    assert st["status"] == "done" and st["duration_s"] >= 0 and st["metrics"]["photos"] == 6
    assert isinstance(st["metrics"]["photos"], int) and st["notes"] == ["a note"]
    lab.stage_start("keyframes")
    lab.stage_start("masking")  # starting the next stage closes a forgotten one
    assert lab.stage("keyframes")["status"] == "done"
    name = lab.finish_failed({"level": "failed", "headline": "x", "reasons": [], "next_steps": ["y"], "score": 0},
                             summary="boom", notes=["try again"])
    assert name == "masking"
    idx = lab.snapshot()
    by = {s["name"]: s for s in idx["stages"]}
    assert by["masking"]["status"] == "failed" and by["masking"]["summary"] == "boom"
    assert by["masking"]["verdict"] == "fail" and "try again" in by["masking"]["notes"]
    assert all(by[n]["status"] == "skipped" for n in STAGE_NAMES[3:])
    assert idx["verdict"]["level"] == "failed"
    json.dumps(idx)  # the index is plain JSON


def test_failure_between_stages_keeps_the_failed_stage():
    lab = _recorder(False)
    lab.stage_start("ingest")
    lab.stage_end("ingest")
    lab.stage_start("keyframes")
    lab.stage_end("keyframes", "failed", summary="2 of 300 frames kept", verdict="fail")
    assert lab.stopped_stage() == "keyframes"
    lab.finish_failed({"level": "failed"}, summary="only 2 frames", notes=["walk slower"])
    st = lab.stage("keyframes")
    assert st["summary"] == "2 of 300 frames kept" and "walk slower" in st["notes"]
    assert lab.stage("masking")["status"] == "skipped"


def test_privacy_gating_without_models():
    """No face/person model: pictures that may show people are not stored; safe pictures are."""
    import cv2

    lab = _recorder(False)
    lab.stage_start("keyframes")
    assert lab.image("keyframes", "sheet", _textured(), "Contact sheet") is None
    assert any("Previews hidden" in n for n in lab.stage("keyframes")["notes"])
    assert lab.image("keyframes", "sheet2", _textured(), "Already blurred", anonymised=True) is None
    entry = lab.image("keyframes", "depth", _textured(1200, 1600), "Depth", blur=False)
    assert entry["kind"] == "image" and (entry["width"], entry["height"]) == (1024, 768)
    assert entry["key"] == "scans/scan123/lab/keyframes/depth.jpg"
    img = cv2.imdecode(np.frombuffer(lab.store.data[entry["key"]], np.uint8), cv2.IMREAD_COLOR)
    assert img.shape == (768, 1024, 3)
    assert list(lab.store.data) == [entry["key"]]


def test_privacy_anonymises_people_before_storing():
    """With a model installed every possibly-identifying picture goes through the anonymiser; known person boxes
    get their head region (top 30 %) blurred even without a face detector."""
    import cv2

    from app.pipeline.masking import FrameDetections

    calls = []

    def anonymiser(img):
        calls.append(img.shape)
        return np.zeros_like(img)

    lab = _recorder(True, anonymiser=anonymiser)
    lab.stage_start("keyframes")
    e = lab.image("keyframes", "sheet", _textured(), "Contact sheet")
    assert calls == [(240, 320, 3)]
    stored = cv2.imdecode(np.frombuffer(lab.store.data[e["key"]], np.uint8), cv2.IMREAD_COLOR)
    assert stored.max() < 10  # the anonymised pixels were stored, not the original
    # known detections for exactly this picture: the blurrer's box rule applies
    lab2 = _recorder(True)
    img = _textured(400, 400)
    mask = np.zeros((400, 400), bool)
    mask[100:380, 150:250] = True
    fd = FrameDetections(mask, 1, [], [(150.0, 100.0, 250.0, 380.0)])
    lab2.stage_start("masking")
    e = lab2.image("masking", "example", img, "Example", people=fd, max_side=400)
    out = cv2.imdecode(np.frombuffer(lab2.store.data[e["key"]], np.uint8), cv2.IMREAD_COLOR).astype(float)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    ref = cv2.imdecode(buf, cv2.IMREAD_COLOR).astype(float)  # the same picture stored without anonymisation
    assert out[110:170, 160:240].std() < 0.5 * ref[110:170, 160:240].std()  # head region blurred
    assert np.abs(out[300:370, 160:240] - ref[300:370, 160:240]).mean() < 1  # the body is kept (box rule: head only)
    assert np.abs(out[300:370, 300:390] - ref[300:370, 300:390]).mean() < 1  # the rest is untouched


def test_points_json_and_upserts(tmp_path):
    from app.pipeline.geometry3d import read_ply_points

    lab = _recorder(False)
    lab.stage_start("fusion")
    P = np.random.default_rng(0).normal(size=(200_000, 3))
    P[5] = np.nan  # non-finite points are dropped
    C = np.random.default_rng(1).integers(0, 255, (200_000, 3), dtype=np.uint8)
    e = lab.points("fusion", "cloud", P, C, "Point cloud", extra={"frame": "upright"})
    assert e["kind"] == "points" and e["count"] == 150_000 and e["frame"] == "upright"
    tmp = tmp_path / "cloud.ply"
    tmp.write_bytes(lab.store.data[e["key"]])
    Q, rgb = read_ply_points(tmp)
    assert Q.shape == (150_000, 3) and rgb.shape == (150_000, 3) and np.isfinite(Q).all()
    lab.stage_end("fusion")
    # the same artifact written again (e.g. in the plan frame) replaces the entry in place
    e2 = lab.points("fusion", "cloud", P[:10], C[:10], "Point cloud", extra={"frame": "plan"})
    arts = lab.stage("fusion")["artifacts"]
    assert len(arts) == 1 and arts[0]["count"] == 9 and arts[0]["frame"] == "plan" and e2["key"] == e["key"]
    t = lab.json("reconstruction", "trajectory", {"cameras": [{"p": np.zeros(3), "d": [0, 0, 1]}] * 3},
                 "Camera path", kind="trajectory")
    assert t["count"] == 3 and json.loads(lab.store.data[t["key"]])["cameras"][0]["p"] == [0.0, 0.0, 0.0]
    j = lab.json("objects", "objects", [{"a": float("nan")}, {"a": 1}], "Objects")
    assert j["count"] == 2 and json.loads(lab.store.data[j["key"]]) == [{"a": None}, {"a": 1}]


def test_reconstruction_items_and_drawings():
    """``Reconstruction.lab`` items from a backend are stored with the recorder's rules."""
    from app.pipeline import lab as labmod

    lab = _recorder(False)
    lab.stage_start("reconstruction")
    rec = SimpleNamespace(method="sfm_cpu", lab=[
        {"kind": "image", "name": "matches", "label": "Matches", "image": _textured()},       # may show people
        {"kind": "image", "name": "residuals", "image": _textured(), "blur": False},          # a plot
        {"kind": "chart", "name": "ba", "data": {"type": "line", "values": np.arange(3)}},
        {"kind": "points", "name": "sparse", "points": np.zeros((5, 3)), "colors": np.zeros((5, 3), np.uint8)},
        "not a dict",
    ])
    assert labmod._rec_items(lab, rec) == 3
    kinds = sorted(a["kind"] for a in lab.stage("reconstruction")["artifacts"])
    assert kinds == ["chart", "image", "points"]
    # drawings used by the stage recorders
    sheet = labmod.contact_sheet([_textured(), _textured(320, 240)], ["#1", "#2"], bars=[1.0, 0.2])
    assert sheet.shape[1] == 1024
    img, lo, hi = labmod.colorize_depth(np.linspace(0.5, 4.0, 120 * 160).reshape(120, 160).astype(np.float32))
    assert img.shape[1] == 480 and 0.5 <= lo < hi <= 4.0
    chart = labmod.histogram_chart(np.r_[np.zeros(500), np.full(300, 2.9), np.random.default_rng(0).uniform(0, 3, 200)],
                                   ceiling=2.9)
    assert chart["type"] == "histogram" and chart["bin_m"] == 0.02 and chart["marks"] == {"floor": 0.0, "ceiling": 2.9}
    assert sum(chart["values"]) == 1000
    td = labmod.TopDown(np.array([[0, 0], [7.2, 5.4]]))
    px = td.px([[0, 0], [7.2, 5.4]])
    assert px[0, 1] > px[1, 1]  # +y points up in the picture


def test_signed_urls_are_relative_and_stable(client):
    from app.pipeline.lab import signed_url
    from app.security import verify_file_signature

    u1, u2 = signed_url("scans/x/lab/ingest/input.json"), signed_url("scans/x/lab/ingest/input.json")
    assert u1 == u2 and u1.startswith("/api/v1/files/scans/x/lab/ingest/input.json?exp=")
    exp, sig = u1.split("exp=")[1].split("&sig=")
    assert verify_file_signature("scans/x/lab/ingest/input.json", int(exp), sig)


@pytest.fixture()
def flat_photos(tmp_path) -> list[Path]:
    """Two feature-less grey photos: nothing can be reconstructed from them."""
    from PIL import Image

    out = []
    for i in range(2):
        p = tmp_path / f"photo_{i + 1:04d}.jpg"
        Image.fromarray(np.full((480, 640, 3), 120 + 10 * i, np.uint8)).save(p, "JPEG")
        out.append(p)
    return out


def test_lab_view_queued_failed_and_retried(client, headers, space, flat_photos):
    h = headers["technician"]
    scan_id = create_photo_scan(client, h, space["id"], flat_photos).json()["scan"]["id"]
    upload_all(client, h, scan_id, flat_photos)
    assert client.post(f"/api/v1/scans/{scan_id}/complete", headers=h).status_code == 200
    # queued: the whole timeline is there, everything pending
    lab = client.get(f"/api/v1/scans/{scan_id}/lab", headers=headers["viewer"]).json()
    assert [s["name"] for s in lab["stages"]] == STAGE_NAMES
    assert all(s["status"] == "pending" for s in lab["stages"])
    assert lab["job"]["status"] == "queued" and lab["verdict"] is None and lab["twin_id"] is None
    assert lab["input"]["kind"] == "photo_set" and [p["name"] for p in lab["input"]["photos"]] == \
        ["photo_0001.jpg", "photo_0002.jpg"]
    assert set(lab["capabilities"]) == {"sfm_cpu", "mono_depth", "person_detector", "face_blur"}
    assert "lab" not in lab["scan"]["quality"]
    assert client.get(f"/api/v1/scans/{scan_id}/lab", headers=headers["outsider"]).status_code == 404

    drain_jobs()
    scan = client.get(f"/api/v1/scans/{scan_id}", headers=h).json()
    assert scan["status"] == "failed" and scan["error"], scan
    lab = client.get(f"/api/v1/scans/{scan_id}/lab", headers=h).json()
    by = {s["name"]: s for s in lab["stages"]}
    assert by["ingest"]["status"] == "done" and by["keyframes"]["status"] == "done"
    failed = [s for s in lab["stages"] if s["status"] == "failed"]
    assert len(failed) == 1
    after = STAGE_NAMES[STAGE_NAMES.index(failed[0]["name"]) + 1:]
    assert all(by[n]["status"] == "skipped" for n in after)
    v = lab["verdict"]
    assert v["level"] == "failed" and v["headline"] and v["score"] == 0
    assert any("overlapping photos" in s for s in v["next_steps"])
    assert scan["lab_verdict"] == {"level": "failed", "headline": v["headline"], "score": 0}
    assert lab["job"]["status"] == "failed"
    # every artifact has a working relative signed URL (no models here: only people-free artifacts exist)
    arts = [a for s in lab["stages"] for a in s["artifacts"]]
    assert any(a["kind"] == "json" and a["key"].endswith("ingest/input.json") for a in arts)
    for a in arts:
        assert a["url"].startswith("/api/v1/files/scans/") and "sig=" in a["url"]
        assert client.get(a["url"]).status_code == 200
    if not lab["capabilities"]["face_blur"] and not lab["capabilities"]["person_detector"]:
        assert not any(a["kind"] == "image" and "/ingest/" in a["key"] for a in arts)
        assert any("Previews hidden" in n for n in by["ingest"]["notes"])

    # retry clears the previous run's Lab
    from app.storage import get_storage

    key = next(a["key"] for a in arts)
    r = client.post(f"/api/v1/scans/{scan_id}/retry", headers=h)
    assert r.status_code == 200 and "lab" not in r.json()["quality"] and r.json()["lab_verdict"] is None
    assert not get_storage().exists(key)
    lab = client.get(f"/api/v1/scans/{scan_id}/lab", headers=h).json()
    assert all(s["status"] == "pending" for s in lab["stages"]) and lab["verdict"] is None
    drain_jobs()
    assert client.get(f"/api/v1/scans/{scan_id}/lab", headers=h).json()["verdict"]["level"] == "failed"


def test_lab_view_while_processing(client, headers, space, flat_photos):
    """Mid-run: finished stages carry artifacts, the running one is marked, the rest are pending."""
    from app.pipeline.lab import LabRecorder

    h = headers["technician"]
    scan_id = create_photo_scan(client, h, space["id"], flat_photos).json()["scan"]["id"]
    lab = LabRecorder(scan_id, enabled_images=False, run_id="run-x")
    lab.begin()
    lab.stage_start("ingest")
    lab.json("ingest", "input", {"kind": "photo_set"}, "Input summary")
    lab.stage_end("ingest", summary="2 photos", verdict="weak")
    lab.stage_start("keyframes")
    view = client.get(f"/api/v1/scans/{scan_id}/lab", headers=headers["viewer"]).json()
    by = {s["name"]: s for s in view["stages"]}
    assert view["run_id"] == "run-x" and view["started_at"].endswith("Z")
    assert by["ingest"]["status"] == "done" and by["ingest"]["summary"] == "2 photos"
    assert by["keyframes"]["status"] == "running"
    assert all(by[n]["status"] == "pending" for n in STAGE_NAMES[2:])
    art = by["ingest"]["artifacts"][0]
    r = client.get(art["url"])
    assert r.status_code == 200 and r.json() == {"kind": "photo_set"}
    # the scan is still uploading here, so nothing else touches it; clean up
    client.post(f"/api/v1/scans/{scan_id}/cancel", headers=h)


def test_cancelled_run_is_cancelled_not_failed(client, headers, space, flat_photos):
    from app.db import SessionLocal
    from app.models import Job

    h = headers["technician"]
    scan_id = create_photo_scan(client, h, space["id"], flat_photos).json()["scan"]["id"]
    upload_all(client, h, scan_id, flat_photos)
    job_id = client.post(f"/api/v1/scans/{scan_id}/complete", headers=h).json()["quality"]["job_id"]
    with SessionLocal() as db:  # a cancel arriving while the worker picks the job up
        db.get(Job, job_id).cancel_requested = True
        db.commit()
    drain_jobs()
    scan = client.get(f"/api/v1/scans/{scan_id}", headers=h).json()
    assert scan["status"] == "cancelled", scan
    lab = client.get(f"/api/v1/scans/{scan_id}/lab", headers=h).json()
    assert lab["verdict"]["level"] == "failed" and "cancel" in lab["verdict"]["headline"].lower()
    assert lab["job"]["status"] == "cancelled"
    assert all(s["status"] in ("skipped", "done") for s in lab["stages"])


class _FakeDetector:
    name = "fake-yolox"

    def __init__(self, boxes):
        self.boxes = boxes
        self.calls = []

    def detect(self, bgr, conf=0.45, max_det=200):
        self.calls.append(conf)
        return [SimpleNamespace(x1=b[0], y1=b[1], x2=b[2], y2=b[3], score=0.9) for b in self.boxes]


def test_box_segmenter_masks_people_on_cpu(monkeypatch):
    from app.pipeline import masking

    det = _FakeDetector([(100, 50, 200, 350), (-20, 300, 40, 500), (10, 10, 10, 30)])  # last one is degenerate
    seg = masking.BoxSegmenter(det)
    assert seg.available and seg.name == "fake-yolox"
    fd = seg(np.zeros((400, 640, 3), np.uint8))
    assert fd.people == 2 and det.calls == [0.35]  # masking prefers recall
    assert fd.boxes[0] == (100.0, 50.0, 200.0, 350.0) and fd.boxes[1] == (0.0, 300.0, 40.0, 400.0)
    assert fd.person_mask[60:340, 110:190].all() and fd.person_mask[45, 95]  # dilated box
    assert not fd.person_mask[200, 400] and fd.objects == []
    # without RF-DETR, get_segmenter() falls back to the box segmenter as soon as a detector exists
    monkeypatch.setattr(masking, "_person_detector", lambda: det)
    assert isinstance(masking.get_segmenter(), masking.BoxSegmenter)
    monkeypatch.setattr(masking, "_person_detector", lambda: None)
    assert not masking.get_segmenter().available
    assert masking.BoxSegmenter(None)(np.zeros((10, 10, 3), np.uint8)).people == 0


def test_face_model_is_discovered_in_the_models_folder():
    from app.config import get_settings
    from app.pipeline import masking

    s = get_settings()
    if s.face_detector_onnx:
        pytest.skip("SDT_FACE_DETECTOR_ONNX is configured explicitly")
    path = s.data_dir / "models" / masking.YUNET_FILE
    if path.exists():  # another test installed a model: discovery is all that can be checked
        assert masking.face_model_path() == path
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"not really a model")
        assert masking.face_model_path() == path
        blur = masking.get_blurrer()  # a broken file must not crash anything: the blurrer is just unavailable
        assert not blur.available and masking.get_blurrer() is blur
    finally:
        path.unlink(missing_ok=True)
    assert masking.face_model_path() is None and not masking.get_blurrer().available
