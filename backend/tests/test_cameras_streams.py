"""Cameras: CRUD for CCTV URLs, video files and browser devices, URL safety, pairing, video upload, the stream manager
(a cv2-generated video with an injected fake detector) and the browser push WebSocket. No network is used."""
from __future__ import annotations

import json
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.config import get_settings
from app.db import SessionLocal
from app.live.hub import hub
from app.live.pairing import PairingError, create_pairing_token, verify_pairing_token
from app.live.streams import effective_settings, streams
from app.live.tracker import Tracker
from app.live.urlcheck import CameraUrlError, mask_url, validate_camera_url
from app.models import AuditLog, Camera, Job
from app.storage import get_storage
from app.vision.person_detector import PersonBox

LAN_URL = "rtsp://admin:secret@192.168.1.10:554/Streaming/Channels/101"
# a 320×240 image mapped onto x 1–13 m, y 1–9 m of the 14×10 m demo café (image y down → plan y up)
IMG_PTS = [[0, 240], [320, 240], [320, 0], [0, 0]]
FLOOR_PTS = [[1, 1], [13, 1], [13, 9], [1, 9]]
CUSTOMER_BOX = PersonBox(150, 120, 170, 200, 0.91)   # foot (160, 200) → (7.0, 2.333) in the seating zone
STAFF_BOX = PersonBox(30, 2, 50, 15, 0.88)           # foot (40, 15) → (2.5, 8.5) in the kitchen zone


class FakeDetector:
    """Stands in for YOLOX: the same two people in every frame (one customer, one member of staff)."""

    name = "fake-yolox"
    input_size = 640

    def __init__(self) -> None:
        self.calls = 0

    def detect(self, bgr, conf=0.45, max_det=200):
        self.calls += 1
        assert bgr.ndim == 3 and bgr.shape[2] == 3
        return [CUSTOMER_BOX, STAFF_BOX][:max_det]


@pytest.fixture()
def fake_detector():
    det = FakeDetector()
    streams.set_detector_factory(lambda: det)
    yield det
    streams.set_detector_factory(None)


def _video(path: Path, frames: int = 40, fps: float = 10.0, size=(320, 240)) -> Path:
    w, h = size
    wr = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    assert wr.isOpened()
    for i in range(frames):
        img = np.full((h, w, 3), (90, 120, 160), np.uint8)
        cv2.rectangle(img, (150 + i % 5, 120), (170 + i % 5, 200), (40, 40, 40), -1)
        wr.write(img)
    wr.release()
    return path


def _jpeg(w: int = 320, h: int = 240) -> bytes:
    img = np.full((h, w, 3), 128, np.uint8)
    cv2.circle(img, (w // 2, h // 2), 30, (0, 0, 255), -1)
    return cv2.imencode(".jpg", img)[1].tobytes()


def _create(client, headers, space_id, role="manager", **body):
    body.setdefault("name", f"{body.get('source', 'prd1')} cam")
    r = client.post(f"/api/v1/spaces/{space_id}/cameras", json=body, headers=headers[role])
    assert r.status_code == 201, r.text
    return r.json()


def _calibrate(client, headers, cam_id):
    r = client.post(f"/api/v1/cameras/{cam_id}/calibrate/manual", headers=headers["manager"],
                    json={"image_points": IMG_PTS, "floor_points": FLOOR_PTS, "image_size": [320, 240]})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "calibrated" and r.json()["coverage"]
    return r.json()


def _token(headers, role):
    return headers[role]["Authorization"].split(" ", 1)[1]


def _wait(cond, timeout=15.0, every=0.1):
    end = time.time() + timeout
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(every)
    return cond()


def _avatars_near(space_id, x, y, tol=0.2):
    snap = hub.space(space_id).snapshot()
    return [a for a in snap["avatars"] if abs(a["x"] - x) < tol and abs(a["y"] - y) < tol]


def _audit_actions(target_id):
    with SessionLocal() as db:
        return [a.action for a in db.scalars(select(AuditLog).where(AuditLog.target_id == target_id))]


# ------------------------------------------------------------------------------------------- CRUD & access
def test_camera_crud_for_new_sources_and_access(client, headers, space):
    sid = space["id"]
    rtsp = _create(client, headers, sid, source="rtsp", rtsp_url=LAN_URL)
    assert rtsp["url_masked"] == "rtsp://admin:***@192.168.1.10:554/Streaming/Channels/101"
    assert "secret" not in json.dumps(rtsp) and "rtsp_url" not in rtsp
    assert rtsp["stream"]["enabled"] is True and rtsp["stream"]["settings"]["fps_target"] == 4.0
    assert "loop" not in rtsp["stream"]["settings"]
    video = _create(client, headers, sid, role="technician", source="file", settings={"fps_target": 6, "loop": False})
    assert video["stream"]["state"] == "idle" and video["stream"]["has_file"] is False
    assert video["stream"]["settings"] == {"fps_target": 6.0, "conf_threshold": 0.45, "default_role": "customer",
                                           "privacy_blur": True, "loop": False, "max_people": 200, "roi": None}
    browser = _create(client, headers, sid, source="browser")
    assert browser["stream"]["state"] == "waiting_device" and browser["url_masked"] is None
    prd1 = _create(client, headers, sid, external_id="cam-x", image_size=[1920, 1080])
    assert prd1["stream"] is None and prd1["source"] == "prd1"

    listed = client.get(f"/api/v1/spaces/{sid}/cameras", headers=headers["planner"])  # live:view is enough to list
    assert listed.status_code == 200
    assert {c["id"] for c in listed.json()} == {rtsp["id"], video["id"], browser["id"], prd1["id"]}
    assert client.get(f"/api/v1/cameras/{video['id']}", headers=headers["approver"]).json()["name"] == "file cam"

    # bad requests
    for body in ({"name": "x", "source": "rtsp"}, {"name": "x", "source": "prd1", "rtsp_url": LAN_URL},
                 {"name": "x", "source": "prd1", "settings": {"fps_target": 3}},
                 {"name": "x", "source": "file", "settings": {"fps_target": 99}},
                 {"name": "x", "source": "webcam"}, {"name": "x", "source": "file", "image_size": [0, 10]}):
        assert client.post(f"/api/v1/spaces/{sid}/cameras", json=body, headers=headers["manager"]).status_code == 422

    # who may do what
    assert client.get(f"/api/v1/spaces/{sid}/cameras", headers=headers["viewer"]).status_code == 403
    assert client.post(f"/api/v1/spaces/{sid}/cameras", json={"name": "v"}, headers=headers["viewer"]).status_code == 403
    assert client.post(f"/api/v1/spaces/{sid}/cameras", json={"name": "p"}, headers=headers["planner"]).status_code == 403
    assert client.post(f"/api/v1/cameras/{video['id']}/stream/stop", headers=headers["planner"]).status_code == 403
    out = headers["outsider"]
    assert client.get(f"/api/v1/spaces/{sid}/cameras", headers=out).status_code == 404
    for method, path in (("get", ""), ("patch", ""), ("delete", ""), ("get", "/stream"), ("post", "/stream/start"),
                         ("post", "/test"), ("post", "/still"), ("get", "/still"), ("post", "/pairing"),
                         ("get", "/floor-polygon"), ("post", "/calibrate/auto")):
        kw = {"json": {"name": "hijack"}} if method == "patch" else {}
        r = getattr(client, method)(f"/api/v1/cameras/{browser['id']}{path}", headers=out, **kw)
        assert r.status_code == 404, (method, path, r.status_code)

    # start/stop, prd1 has no stream
    assert client.post(f"/api/v1/cameras/{prd1['id']}/stream/start", headers=headers["manager"]).status_code == 422
    stopped = client.post(f"/api/v1/cameras/{rtsp['id']}/stream/stop", headers=headers["manager"]).json()
    assert stopped["stream"]["enabled"] is False and stopped["stream"]["state"] == "stopped"
    started = client.post(f"/api/v1/cameras/{rtsp['id']}/stream/start", headers=headers["technician"]).json()
    assert started["stream"]["enabled"] is True

    st = client.get(f"/api/v1/cameras/{video['id']}/stream", headers=headers["manager"]).json()
    assert st["preview_url"].startswith(f"/api/v1/cameras/{video['id']}/preview.mjpg?exp=")
    assert st["snapshot_url"].startswith(f"/api/v1/cameras/{video['id']}/snapshot.jpg?exp=")
    assert client.get(f"/api/v1/cameras/{prd1['id']}/stream", headers=headers["manager"]).status_code == 422

    assert client.delete(f"/api/v1/cameras/{rtsp['id']}", headers=headers["manager"]).status_code == 204
    assert client.get(f"/api/v1/cameras/{rtsp['id']}", headers=headers["manager"]).status_code == 404
    actions = _audit_actions(rtsp["id"])
    assert {"camera.create", "camera.stream_stop", "camera.stream_start", "camera.delete"} <= set(actions)
    for cam in (video, browser):  # leave nothing enabled behind for other tests
        client.post(f"/api/v1/cameras/{cam['id']}/stream/stop", headers=headers["manager"])


# ------------------------------------------------------------------------------------------- URL safety
@pytest.mark.parametrize("url", [
    "file:///C:/Windows/win.ini", "FILE:///etc/passwd", "concat:rtsp://a|rtsp://b", "pipe:0", "data:text/plain,hi",
    "subfile:,,start,0,end,0,,:rtsp://1.2.3.4/x", "rtsp://1.2.3.4/a|b", "rtsp://1.2.3.4/a b", "rtsp://1.2.3.4/\nx",
    "ftp://192.168.1.10/x", "gopher://192.168.1.10/", "rtsp:///nohost", "", "   ",
    "http://169.254.169.254/latest/meta-data", "http://[fe80::1]/x", "http://[::ffff:169.254.169.254]/",
    "http://[64:ff9b::a9fe:a9fe]/", "http://100.100.100.200/", "http://[fd00:ec2::254]/", "rtsp://224.0.0.5:554/x",
    "http://0.0.0.0:8080/", "http://255.255.255.255/", "rtsp://192.168.1.10:99999/x",
])
def test_url_validator_refuses_dangerous_urls(url):
    with pytest.raises(CameraUrlError):
        validate_camera_url(url, allow_loopback=True, allow_private=True)


def test_url_validator_lan_loopback_and_private_settings():
    assert validate_camera_url(LAN_URL, allow_loopback=False, allow_private=True) == LAN_URL
    assert validate_camera_url("RTSP://10.0.0.5/stream1", allow_loopback=False, allow_private=True) == \
        "rtsp://10.0.0.5/stream1"
    assert validate_camera_url("https://8.8.8.8/live.m3u8", allow_loopback=False, allow_private=False)
    with pytest.raises(CameraUrlError):
        validate_camera_url(LAN_URL, allow_loopback=True, allow_private=False)
    for url in ("rtsp://127.0.0.1:8554/live", "http://localhost:8080/video.mjpg", "http://[::1]/x"):
        assert validate_camera_url(url, allow_loopback=True, allow_private=True)
        with pytest.raises(CameraUrlError):
            validate_camera_url(url, allow_loopback=False, allow_private=True)
    assert mask_url("rtsps://user:p%40ss@cam.local:322/s?pwd=x&channel=1") == \
        "rtsps://user:***@cam.local:322/s?pwd=***&channel=1"
    assert mask_url("http://[fe80::1]:8080/a") == "http://[fe80::1]:8080/a" and mask_url(None) is None


def test_create_and_patch_follow_the_loopback_setting(client, headers, space, monkeypatch):
    sid = space["id"]
    s = get_settings()
    monkeypatch.setattr(s, "allow_loopback_cameras", False)
    body = {"name": "local", "source": "rtsp", "rtsp_url": "rtsp://127.0.0.1:8554/live"}
    r = client.post(f"/api/v1/spaces/{sid}/cameras", json=body, headers=headers["manager"])
    assert r.status_code == 422 and r.json()["detail"]["code"] == "camera_url_invalid"
    monkeypatch.setattr(s, "allow_loopback_cameras", True)
    cam = _create(client, headers, sid, **body)
    client.post(f"/api/v1/cameras/{cam['id']}/stream/stop", headers=headers["manager"])
    monkeypatch.setattr(s, "allow_loopback_cameras", False)
    r = client.patch(f"/api/v1/cameras/{cam['id']}", json={"rtsp_url": "http://localhost:9000/x"},
                     headers=headers["manager"])
    assert r.status_code == 422
    monkeypatch.setattr(s, "allow_private_cameras", False)
    r = client.post(f"/api/v1/spaces/{sid}/cameras", json={"name": "lan", "source": "rtsp", "rtsp_url": LAN_URL},
                    headers=headers["manager"])
    assert r.status_code == 422


def test_patch_is_validated_and_audited(client, headers, space):
    sid = space["id"]
    cam = _create(client, headers, sid, source="rtsp", rtsp_url=LAN_URL)
    m = headers["manager"]
    for bad in ({"rtsp_url": "file:///C:/Windows/win.ini"}, {"rtsp_url": "http://169.254.169.254/latest"},
                {"rtsp_url": ""}, {"name": ""}, {"settings": {"fps_target": 50}}, {"settings": {"bogus": 1}},
                {"settings": {"roi": [[0, 0], [1, 1]]}}, {"image_size": [10, 99999]}):
        r = client.patch(f"/api/v1/cameras/{cam['id']}", json=bad, headers=m)
        assert r.status_code == 422, (bad, r.text)
    with SessionLocal() as db:
        assert db.get(Camera, cam["id"]).rtsp_url == LAN_URL
    r = client.patch(f"/api/v1/cameras/{cam['id']}", headers=m,
                     json={"rtsp_url": "rtsp://viewer:pw@192.168.1.11:554/h264", "name": "Door",
                           "settings": {"conf_threshold": 0.6, "roi": [[0, 0], [100, 0], [100, 100]]}})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["url_masked"] == "rtsp://viewer:***@192.168.1.11:554/h264" and out["name"] == "Door"
    assert out["stream"]["settings"]["conf_threshold"] == 0.6 and out["stream"]["settings"]["fps_target"] == 4.0
    assert out["stream"]["settings"]["roi"] == [[0, 0], [100, 0], [100, 100]]
    out = client.patch(f"/api/v1/cameras/{cam['id']}", json={"settings": {"roi": None}}, headers=m).json()
    assert out["stream"]["settings"]["roi"] is None and out["stream"]["settings"]["conf_threshold"] == 0.6
    prd1 = _create(client, headers, sid)
    assert client.patch(f"/api/v1/cameras/{prd1['id']}", json={"rtsp_url": LAN_URL}, headers=m).status_code == 422
    assert client.patch(f"/api/v1/cameras/{prd1['id']}", json={"settings": {"fps_target": 2}},
                        headers=m).status_code == 422
    assert _audit_actions(cam["id"]).count("camera.update") == 2
    client.post(f"/api/v1/cameras/{cam['id']}/stream/stop", headers=m)


def test_auto_calibration_targets_only_this_camera(client, headers, space):
    """The request body can no longer re-target the job at another camera (IDOR)."""
    from app.jobs.queue import cancel
    from app.live.calibration import on_autocalibrate_failed

    sid = space["id"]
    m = headers["manager"]
    cam = _create(client, headers, sid, source="rtsp", rtsp_url=LAN_URL)
    client.post(f"/api/v1/cameras/{cam['id']}/stream/stop", headers=m)
    r = client.post(f"/api/v1/cameras/{cam['id']}/calibrate/auto", json={"camera_id": "another-orgs-camera"},
                    headers=m)
    assert r.status_code == 202, r.text
    with SessionLocal() as db:
        job = db.get(Job, r.json()["job_id"])
        assert job.payload == {"camera_id": cam["id"]} and job.kind == "camera.autocalibrate"
        cancel(db, job.id)  # nothing may try to reach 192.168.1.10 in other tests
        assert db.get(Camera, cam["id"]).status == "calibrating"
    on_autocalibrate_failed({"camera_id": cam["id"]}, "RuntimeError: boom\ntraceback…")
    got = client.get(f"/api/v1/cameras/{cam['id']}", headers=m).json()
    assert got["status"] == "calibration_failed" and "boom" in got["calibration"]["auto_error"]
    prd1 = _create(client, headers, sid)
    assert client.post(f"/api/v1/cameras/{prd1['id']}/calibrate/auto", headers=m).status_code == 422
    video = _create(client, headers, sid, source="file")
    r = client.post(f"/api/v1/cameras/{video['id']}/calibrate/auto", headers=m)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "no_video"
    assert "camera.calibrate" in _audit_actions(cam["id"])


def test_calibration_helpers_read_files_refuse_unsafe_urls_and_never_stick(client, headers, cafe_twin, tmp_path):
    from app.live.calibration import background_frame, on_autocalibrate_failed
    from app.pipeline.bundle import PipelineError

    still = background_frame(str(_video(tmp_path / "bg.mp4")), frames=10, is_file=True)
    assert still.shape == (240, 320, 3) and still.dtype == np.uint8
    for url in ("file:///C:/Windows/win.ini", "http://169.254.169.254/latest/meta-data"):
        with pytest.raises(PipelineError):
            background_frame(url)
    # a failed auto-calibration keeps an earlier manual calibration in use
    cam = _create(client, headers, cafe_twin["space"]["id"], source="browser")
    calibrated = _calibrate(client, headers, cam["id"])
    xs = [p[0] for p in calibrated["coverage"]]
    ys = [p[1] for p in calibrated["coverage"]]
    assert 0 <= min(xs) and max(xs) <= 14 and 0 <= min(ys) and max(ys) <= 10   # clipped to the café plan
    with SessionLocal() as db:
        db.get(Camera, cam["id"]).status = "calibrating"
        db.commit()
    on_autocalibrate_failed({"camera_id": cam["id"]}, "PipelineError: no floor visible")
    got = client.get(f"/api/v1/cameras/{cam['id']}", headers=headers["manager"]).json()
    assert got["status"] == "calibrated" and got["calibration"]["method"] == "manual"
    assert "no floor visible" in got["calibration"]["auto_error"]


# ------------------------------------------------------------------------------------------- pairing
def test_pairing_tokens(client, headers, space):
    sid = space["id"]
    cam = _create(client, headers, sid, source="browser")
    other = _create(client, headers, sid, source="browser")
    r = client.post(f"/api/v1/cameras/{cam['id']}/pairing", headers=headers["technician"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["path"] == f"/device/{cam['id']}?pair={body['token']}" and body["expires_at"].endswith("Z")
    claims = verify_pairing_token(body["token"], cam["id"])
    assert 11.9 * 3600 < claims.expires_at - time.time() <= 12 * 3600
    with pytest.raises(PairingError):
        verify_pairing_token(body["token"], other["id"])          # bound to one camera
    expired, _ = create_pairing_token(cam["id"], claims.org_id, ttl_s=-5)
    with pytest.raises(PairingError):
        verify_pairing_token(expired, cam["id"])
    prefix, payload, sig = body["token"].split(".")
    for forged in (f"{prefix}.{payload}.{sig[:-2]}AA", f"{prefix}.{payload[:-2]}.{sig}", "garbage", ""):
        with pytest.raises(PairingError):
            verify_pairing_token(forged, cam["id"])
    rtsp = _create(client, headers, sid, source="rtsp", rtsp_url=LAN_URL)
    client.post(f"/api/v1/cameras/{rtsp['id']}/stream/stop", headers=headers["manager"])
    assert client.post(f"/api/v1/cameras/{rtsp['id']}/pairing", headers=headers["manager"]).status_code == 422
    assert client.post(f"/api/v1/cameras/{cam['id']}/pairing", headers=headers["viewer"]).status_code == 403
    assert "camera.pairing" in _audit_actions(cam["id"])


# ------------------------------------------------------------------------------------------- video files
def test_video_upload_is_probed_and_stored(client, headers, space, tmp_path):
    sid = space["id"]
    m = headers["manager"]
    cam = _create(client, headers, sid, source="file")
    clip = _video(tmp_path / "clip.mp4")
    with open(clip, "rb") as f:
        r = client.post(f"/api/v1/cameras/{cam['id']}/video", files={"file": ("lobby.MP4", f, "video/mp4")}, headers=m)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["image_size"] == [320, 240] and out["stream"]["has_file"] is True
    assert get_storage().exists(f"cameras/{cam['id']}/loop.mp4")
    bad = client.post(f"/api/v1/cameras/{cam['id']}/video", files={"file": ("x.mp4", b"not a video" * 100, "video/mp4")},
                      headers=m)
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "video_unreadable"
    assert client.post(f"/api/v1/cameras/{cam['id']}/video", files={"file": ("x.txt", b"hello", "text/plain")},
                       headers=m).status_code == 422
    assert client.post(f"/api/v1/cameras/{cam['id']}/video", data={"other": "1"}, headers=m).status_code == 422
    rtsp = _create(client, headers, sid, source="rtsp", rtsp_url=LAN_URL)
    client.post(f"/api/v1/cameras/{rtsp['id']}/stream/stop", headers=m)
    with open(clip, "rb") as f:
        assert client.post(f"/api/v1/cameras/{rtsp['id']}/video", files={"file": ("a.mp4", f, "video/mp4")},
                           headers=m).status_code == 422
    with open(clip, "rb") as f:
        assert client.post(f"/api/v1/cameras/{cam['id']}/video", files={"file": ("a.mp4", f, "video/mp4")},
                           headers=headers["viewer"]).status_code == 403
    # the camera test endpoint reads the stored file and returns a blurred snapshot
    t = client.post(f"/api/v1/cameras/{cam['id']}/test", headers=m).json()
    assert t["ok"] is True and (t["width"], t["height"]) == (320, 240) and t["snapshot"].startswith("data:image/jpeg")
    assert client.post(f"/api/v1/cameras/{rtsp['id']}/still", headers=headers["outsider"]).status_code == 404
    browser = _create(client, headers, sid, source="browser")
    assert client.post(f"/api/v1/cameras/{browser['id']}/test", headers=m).status_code == 422
    assert client.post(f"/api/v1/cameras/{browser['id']}/still", headers=m).status_code == 422
    # deleting the camera removes its files
    assert client.delete(f"/api/v1/cameras/{cam['id']}", headers=m).status_code == 204
    assert not get_storage().exists(f"cameras/{cam['id']}/loop.mp4")


def test_still_upload_is_reencoded_and_sets_the_image_size(client, headers, space):
    sid = space["id"]
    m = headers["manager"]
    cam = _create(client, headers, sid, source="browser")
    assert client.get(f"/api/v1/cameras/{cam['id']}/still", headers=m).status_code == 404
    img = np.full((480, 640, 3), 200, np.uint8)
    png = cv2.imencode(".png", img)[1].tobytes()
    r = client.post(f"/api/v1/cameras/{cam['id']}/still/upload", files={"file": ("s.png", png, "image/png")}, headers=m)
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["width"], out["height"]) == (640, 480) and out["url"].startswith(f"/api/v1/files/cameras/{cam['id']}/")
    assert client.get(f"/api/v1/cameras/{cam['id']}", headers=m).json()["image_size"] == [640, 480]
    f = client.get(out["url"])
    assert f.status_code == 200 and f.content[:2] == b"\xff\xd8"  # stored as JPEG
    assert client.get(f"/api/v1/cameras/{cam['id']}/still", headers=m).json()["width"] == 640
    bad = client.post(f"/api/v1/cameras/{cam['id']}/still/upload", files={"file": ("s.jpg", b"nope", "image/jpeg")},
                      headers=m)
    assert bad.status_code == 422
    # a signed snapshot falls back to the stored still while nothing streams
    q = client.get(f"/api/v1/cameras/{cam['id']}/stream", headers=m).json()["snapshot_url"]
    snap = client.get(q)
    assert snap.status_code == 200 and snap.headers["cache-control"] == "no-store"


# ------------------------------------------------------------------------------------------- signed URLs
def test_preview_and_snapshot_urls_need_a_valid_signature(client, headers, space):
    from app.security import sign_file_key

    sid = space["id"]
    cam = _create(client, headers, sid, source="browser")
    other = _create(client, headers, sid, source="browser")
    exp, sig = sign_file_key(f"cam/{other['id']}", ttl_s=60)   # valid, but for another camera
    old_exp, old_sig = sign_file_key(f"cam/{cam['id']}", ttl_s=60)
    for path in ("snapshot.jpg", "preview.mjpg"):
        base = f"/api/v1/cameras/{cam['id']}/{path}"
        assert client.get(f"{base}?exp={exp}&sig={sig}").status_code == 403
        assert client.get(f"{base}?exp={int(time.time()) + 60}&sig=0123456789abcdef0123456789abcdef").status_code == 403
        assert client.get(f"{base}?exp={old_exp - 3600}&sig={old_sig}").status_code == 403
        assert client.get(base).status_code == 422
    assert client.get(f"/api/v1/cameras/{cam['id']}/snapshot.jpg?exp={old_exp}&sig={old_sig}").status_code == 404


# ------------------------------------------------------------------------------------------- the stream manager
def test_tracker_keeps_ids_while_people_walk():
    tr = Tracker(max_age_s=1.5, min_hits=2)
    ids = []
    for k in range(6):  # 3 Hz, walking 25 px per frame: IoU drops, the centre distance keeps the match
        out = tr.update([PersonBox(100 + 25 * k, 100, 140 + 25 * k, 200, 0.9),
                         PersonBox(500, 50, 540, 150, 0.8)], t=k / 3)
        ids.append((out[0].id, out[1].id))
        assert out[0].confirmed == (k >= 1)
    assert len(set(ids)) == 1 and ids[0][0] != ids[0][1]
    later = tr.update([PersonBox(250, 100, 290, 200, 0.9)], t=10.0)  # long gap: a new track
    assert later[0].id not in ids[0] and not later[0].confirmed
    tr.reset("2.")
    assert tr.update([PersonBox(0, 0, 10, 30, 0.5)], t=11.0)[0].id.startswith("2.")


def test_effective_settings_clamps_stored_values():
    s = effective_settings({"fps_target": 99, "conf_threshold": -1, "default_role": "boss", "max_people": 0,
                            "privacy_blur": "no", "roi": [[0, 0], [1, "x"]]}, "file")
    assert s == {"fps_target": 10.0, "conf_threshold": 0.05, "default_role": "customer", "privacy_blur": True,
                 "loop": True, "max_people": 1, "roi": None}


def test_stream_manager_puts_people_from_a_video_file_on_the_twin(client, headers, cafe_twin, tmp_path, fake_detector):
    sid = cafe_twin["space"]["id"]
    m = headers["manager"]
    cam = _create(client, headers, sid, source="file", name="Lobby loop", settings={"fps_target": 10})
    with open(_video(tmp_path / "lobby.mp4"), "rb") as f:
        assert client.post(f"/api/v1/cameras/{cam['id']}/video", files={"file": ("lobby.mp4", f, "video/mp4")},
                           headers=m).status_code == 200
    _calibrate(client, headers, cam["id"])
    streams.start(spaces={sid})
    try:
        streams.reconcile(cam["id"])
        customer = _wait(lambda: _avatars_near(sid, 7.0, 2.333))
        staff = _wait(lambda: _avatars_near(sid, 2.5, 8.5))
        assert customer and customer[0]["role"] == "customer"     # seating zone → the default role
        assert staff and staff[0]["role"] == "employee"           # kitchen zone → staff
        st = _wait(lambda: (lambda s: s if s["fps"] else None)(
            client.get(f"/api/v1/cameras/{cam['id']}/stream", headers=m).json()))
        assert st["state"] == "running" and st["people"] == 2 and st["detector"] == "fake-yolox"
        assert st["frame_size"] == [320, 240] and st["latency_ms"] is not None and st["last_frame_at"].endswith("Z")
        assert fake_detector.calls >= 2
        # previews: signed snapshot and a bounded MJPEG stream, never cached and never gzipped
        snap = client.get(st["snapshot_url"])
        assert snap.status_code == 200 and snap.headers["content-type"] == "image/jpeg"
        assert snap.headers["cache-control"] == "no-store"
        assert cv2.imdecode(np.frombuffer(snap.content, np.uint8), cv2.IMREAD_COLOR).shape[:2] == (240, 320)
        r = client.get(st["preview_url"] + "&frames=2", headers={"Accept-Encoding": "gzip"})
        assert r.status_code == 200 and r.headers["content-type"].startswith("multipart/x-mixed-replace")
        assert r.headers["content-encoding"] == "identity" and r.headers["cache-control"] == "no-store"
        assert r.content.count(b"--frame\r\nContent-Type: image/jpeg") == 2
        # a calibration still from the running stream (no second connection)
        still = client.post(f"/api/v1/cameras/{cam['id']}/still", headers=m)
        assert still.status_code == 200, still.text
        assert (still.json()["width"], still.json()["height"]) == (320, 240)
        # the twin's live snapshot carries anonymous positions only
        live = client.get(f"/api/v1/spaces/{sid}/live", headers=m).json()
        assert live["counts"]["total"] >= 2 and "jpeg" not in json.dumps(live)
        stopped = client.post(f"/api/v1/cameras/{cam['id']}/stream/stop", headers=m).json()
        assert stopped["stream"]["state"] == "stopped" and stopped["stream"]["people"] == 0
        assert _wait(lambda: cam["id"] not in streams._workers, timeout=5)
    finally:
        streams.stop(5.0)


# ------------------------------------------------------------------------------------------- browser devices
def test_browser_push_websocket(client, headers, cafe_twin, fake_detector):
    sid = cafe_twin["space"]["id"]
    m = headers["manager"]
    cam = _create(client, headers, sid, source="browser", name="Phone")
    _calibrate(client, headers, cam["id"])
    url = f"/api/v1/cameras/{cam['id']}/push"
    with client.websocket_connect(f"{url}?token={_token(headers, 'technician')}") as ws:
        ws.send_text(json.dumps({"type": "hello", "device": "pytest browser", "facing": "environment"}))
        replies = []
        for _ in range(3):
            ws.send_bytes(_jpeg())
            replies.append(ws.receive_json())
        assert [r["type"] for r in replies] == ["result"] * 3 and [r["seq"] for r in replies] == [1, 2, 3]
        last = replies[-1]
        assert last["frame_size"] == [320, 240] and last["people"] == 2 and last["calibrated"] is True
        floors = sorted(tuple(d["floor"]) for d in last["detections"])
        assert floors == [pytest.approx((2.5, 8.5), abs=0.01), pytest.approx((7.0, 2.333), abs=0.01)]
        assert len({d["id"] for r in replies for d in r["detections"]}) == 2   # stable ids across frames
        assert _avatars_near(sid, 7.0, 2.333) and _avatars_near(sid, 2.5, 8.5)
        st = client.get(f"/api/v1/cameras/{cam['id']}/stream", headers=m).json()
        assert st["state"] == "running" and st["device"] == "pytest browser · environment" and st["people"] == 2
        snap = client.get(st["snapshot_url"])
        assert snap.status_code == 200 and snap.headers["content-type"] == "image/jpeg"
        ws.send_bytes(b"\xff\xd8 definitely not a jpeg")
        assert ws.receive_json() == {"type": "error", "message": "could not decode the frame; send JPEG images"}
        ws.send_bytes(b"\0" * (2 * 1024 * 1024 + 1))
        err = ws.receive_json()
        assert err["type"] == "error" and "2 MB" in err["message"]
    assert _wait(lambda: client.get(f"/api/v1/cameras/{cam['id']}/stream", headers=m).json()["state"]
                 == "waiting_device", timeout=5)

    # a phone paired by QR code needs no login
    token = client.post(f"/api/v1/cameras/{cam['id']}/pairing", headers=m).json()["token"]
    with client.websocket_connect(f"{url}?pair={token}") as ws:
        ws.send_bytes(_jpeg(640, 480))
        reply = ws.receive_json()
        assert reply["type"] == "result" and reply["frame_size"] == [640, 480]

    def refused(path: str) -> int:
        with pytest.raises(WebSocketDisconnect) as e:
            with client.websocket_connect(path) as ws:
                ws.send_bytes(_jpeg())
                ws.receive_json()
        return e.value.code

    other = _create(client, headers, sid, source="browser")
    assert refused(f"{url}?pair={token}".replace(cam["id"], other["id"])) == 4401   # token of another camera
    assert refused(f"{url}?token=not-a-jwt") == 4401
    assert refused(url) == 4401
    assert refused(f"{url}?token={_token(headers, 'viewer')}") == 4403
    assert refused(f"{url}?token={_token(headers, 'planner')}") == 4403
    assert refused(f"{url}?token={_token(headers, 'outsider')}") == 4404
    rtsp = _create(client, headers, sid, source="rtsp", rtsp_url=LAN_URL)
    client.post(f"/api/v1/cameras/{rtsp['id']}/stream/stop", headers=m)
    assert refused(f"/api/v1/cameras/{rtsp['id']}/push?token={_token(headers, 'manager')}") == 4403
    client.post(f"/api/v1/cameras/{cam['id']}/stream/stop", headers=m)
    assert refused(f"{url}?token={_token(headers, 'manager')}") == 4409             # stopped on the Cameras page


def test_system_lan(client, headers):
    r = client.get("/api/v1/system/lan", headers=headers["viewer"])
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body["hosts"], list) and all(not h.startswith("127.") for h in body["hosts"])
    assert "HTTPS" in body["https_hint"]
    assert client.get("/api/v1/system/lan").status_code == 401
