"""Photo sets: declaring, uploading and validating photos (HEIC, size, EXIF focal/orientation), and turning them into
keyframes (upright, EXIF/GPS stripped, intrinsics from the 35 mm focal length). Also the other image-only inputs:
plain videos honour rotation metadata, and browser WebM recordings without a duration header are measured."""
from __future__ import annotations

import hashlib
import math
from pathlib import Path

import numpy as np
import pytest

from tests.conftest import drain_jobs

F35 = 26.0  # a typical phone main camera (35 mm equivalent)


def render_photos(out: Path, n: int = 6, w: int = 640, h: int = 480, f35: float | None = F35,
                  orientation6: set[int] = frozenset(), gps: bool = True) -> list[Path]:
    """Synthetic room photos taken from the middle of the room, turning on the spot (JPEG with EXIF written by
    Pillow). Photos listed in ``orientation6`` are stored sideways with EXIF Orientation=6, as phones do."""
    from PIL import Image

    from app.pipeline.synthetic import default_scene, look_at, render

    scene = default_scene()
    f = (f35 or F35) * math.hypot(w, h) / 43.27
    K = np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1.0]])
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(n):
        yaw = 2 * math.pi * i / n
        eye = np.array([scene.W / 2 + 0.4 * math.cos(yaw), scene.D / 2 + 0.3 * math.sin(yaw), 1.4])
        fwd = np.array([math.cos(yaw), math.sin(yaw), -0.15])
        bgr, _ = render(scene, K, look_at(eye, eye + fwd), w, h)
        rgb = bgr[:, :, ::-1]
        exif = Image.Exif()
        if i in orientation6:
            rgb = np.ascontiguousarray(np.rot90(rgb, 1))  # stored sideways; viewers rotate it back (90° clockwise)
            exif[0x0112] = 6
        if f35:
            exif.get_ifd(0x8769)[0xA405] = int(f35)
        if gps:
            g = exif.get_ifd(0x8825)
            g[1], g[2] = "S", (6.0, 12.0, 30.5)
        p = out / f"photo_{i + 1:04d}.jpg"
        Image.fromarray(rgb).save(p, "JPEG", quality=92, exif=exif.tobytes())
        paths.append(p)
    return paths


def decl(paths: list[Path]) -> list[dict]:
    return [{"name": p.name, "size": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
            for p in paths]


def upload_all(client, h, scan_id: str, paths: list[Path]) -> None:
    for p in paths:
        r = client.put(f"/api/v1/scans/{scan_id}/files/{p.name}?offset=0", content=p.read_bytes(),
                       headers={**h, "Content-Type": "application/octet-stream"})
        assert r.status_code == 200 and r.json()["complete"], r.text


def create_photo_scan(client, h, space_id: str, paths: list[Path], **extra):
    body = {"kind": "photo_set", "owner_consent": True, "files": decl(paths), **extra}
    return client.post(f"/api/v1/spaces/{space_id}/scans", json=body, headers=h)


@pytest.fixture(scope="module")
def photos(tmp_path_factory) -> list[Path]:
    return render_photos(tmp_path_factory.mktemp("photos"), n=6, orientation6={2})


def _detail(r) -> dict:
    d = r.json()["detail"]
    return d if isinstance(d, dict) else {"list": d}


def test_photo_set_declaration_errors(client, headers, space, photos):
    h = headers["technician"]
    url = f"/api/v1/spaces/{space['id']}/scans"
    one = decl(photos[:1])
    video = {"name": "video.mp4", "size": 1000}
    # no photos
    r = client.post(url, json={"kind": "photo_set", "owner_consent": True, "files": [video]}, headers=h)
    assert r.status_code == 422 and _detail(r)["code"] == "photos_required"
    # a video mixed into a photo set, and photos in a video scan
    r = client.post(url, json={"kind": "photo_set", "owner_consent": True, "files": one + [video]}, headers=h)
    assert r.status_code == 422 and _detail(r)["code"] == "photo_set_files"
    r = client.post(url, json={"kind": "video_upload", "owner_consent": True, "files": one + [video]}, headers=h)
    assert r.status_code == 422 and _detail(r)["code"] == "photos_not_allowed"
    # names must follow photo_NNNN.<jpg|jpeg|png|webp>
    for bad in ("IMG_1234.jpg", "photo_1.jpg", "photo_0001.gif", "../photo_0001.jpg", "photo_0001.jpg.exe"):
        r = client.post(url, json={"kind": "photo_set", "owner_consent": True,
                                   "files": [{"name": bad, "size": 10}]}, headers=h)
        assert r.status_code == 422, bad
    # HEIC is refused up front with a hint to export JPEG
    r = client.post(url, json={"kind": "photo_set", "owner_consent": True,
                               "files": one + [{"name": "photo_0002.HEIC", "size": 10}]}, headers=h)
    d = _detail(r)
    assert r.status_code == 422 and d["code"] == "photo_unreadable" and "JPEG" in d["hint"]
    # at most 600 files; capture hints are range-checked
    many = [{"name": f"photo_{i:04d}.jpg", "size": 10} for i in range(601)]
    assert client.post(url, json={"kind": "photo_set", "owner_consent": True, "files": many},
                       headers=h).status_code == 422
    r = client.post(url, json={"kind": "photo_set", "owner_consent": True, "files": one,
                               "capture_hints": {"hfov_deg": 10}}, headers=h)
    assert r.status_code == 422
    # upper-case extensions are fine; consent and permissions still apply
    ok = [{"name": "photo_0001.JPG", "size": 10}]
    r = client.post(url, json={"kind": "photo_set", "owner_consent": False, "files": ok}, headers=h)
    assert r.status_code == 422 and _detail(r)["code"] == "consent_required"
    assert client.post(url, json={"kind": "photo_set", "owner_consent": True, "files": ok},
                       headers=headers["viewer"]).status_code == 403
    r = client.post(url, json={"kind": "photo_set", "owner_consent": True, "files": ok,
                               "capture_hints": {"hfov_deg": 70, "camera_height_m": 1.2, "source": "browser"}},
                    headers=h)
    assert r.status_code == 201, r.text
    scan = client.get(f"/api/v1/scans/{r.json()['scan']['id']}", headers=h).json()
    assert scan["kind"] == "photo_set" and scan["status"] == "uploading"


def test_photo_upload_rejects_heic_content_and_small_photos(client, headers, space, tmp_path):
    from PIL import Image

    h = headers["technician"]
    heic = tmp_path / "photo_0001.jpg"  # a HEIC file with a .jpg name (renamed by a client)
    heic.write_bytes(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 2000)
    r = create_photo_scan(client, h, space["id"], [heic])
    assert r.status_code == 201, r.text
    scan_id = r.json()["scan"]["id"]
    upload_all(client, h, scan_id, [heic])
    r = client.post(f"/api/v1/scans/{scan_id}/complete", headers=h)
    d = _detail(r)
    assert r.status_code == 422 and d["code"] == "photo_unreadable" and "JPEG" in d["hint"] and d["file"] == heic.name

    small = tmp_path / "small" / "photo_0001.jpg"
    small.parent.mkdir()
    Image.fromarray(np.full((240, 320, 3), 128, np.uint8)).save(small, "JPEG")
    scan_id = create_photo_scan(client, h, space["id"], [small]).json()["scan"]["id"]
    upload_all(client, h, scan_id, [small])
    r = client.post(f"/api/v1/scans/{scan_id}/complete", headers=h)
    assert r.status_code == 422 and _detail(r)["code"] == "photo_too_small"

    junk = tmp_path / "junk" / "photo_0001.png"
    junk.parent.mkdir()
    junk.write_bytes(b"not an image at all" * 50)
    scan_id = create_photo_scan(client, h, space["id"], [junk]).json()["scan"]["id"]
    upload_all(client, h, scan_id, [junk])
    r = client.post(f"/api/v1/scans/{scan_id}/complete", headers=h)
    assert r.status_code == 422 and _detail(r)["code"] == "photo_unreadable"


def test_photo_upload_probes_size_and_focal(client, headers, space, photos):
    h = headers["technician"]
    r = create_photo_scan(client, h, space["id"], photos, capture_hints={"source": "upload"})
    assert r.status_code == 201, r.text
    scan_id = r.json()["scan"]["id"]
    upload_all(client, h, scan_id, photos)
    r = client.post(f"/api/v1/scans/{scan_id}/complete", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "queued", r.text
    probes = r.json()["quality"]["photos"]
    assert [p["name"] for p in probes] == [p.name for p in photos]
    for i, p in enumerate(probes):
        assert (p["width"], p["height"]) == (640, 480), p  # the sideways one is reported upright
        assert p["f35"] == F35
    # nothing is processed here; another test drives the pipeline
    client.post(f"/api/v1/scans/{scan_id}/cancel", headers=h)


def test_probe_photo_reads_exif(tmp_path):
    from app.services.uploads import UploadError, probe_photo

    p = render_photos(tmp_path, n=1, orientation6={0}, f35=24)[0]
    from PIL import Image

    with Image.open(p) as im:
        assert im.size == (480, 640)  # stored sideways
    info = probe_photo(p)
    assert info == {"name": p.name, "width": 640, "height": 480, "f35": 24.0}
    q = render_photos(tmp_path / "nofocal", n=1, f35=None)[0]
    assert "f35" not in probe_photo(q)
    big = tmp_path / "photo_0009.png"
    Image.new("RGB", (9000, 7000)).save(big)
    with pytest.raises(UploadError) as e:
        probe_photo(big)
    assert e.value.code == "photo_too_large"


def test_select_photo_keyframes_upright_and_stripped(tmp_path):
    import cv2
    from PIL import Image

    from app.pipeline.bundle import load_bundle
    from app.pipeline.frames import FILM_DIAGONAL_MM, select_photo_keyframes

    render_photos(tmp_path / "in", n=3, orientation6={1})
    plain = render_photos(tmp_path / "ref", n=3, gps=False)  # same views, stored upright
    (tmp_path / "in" / "photo_0004.jpg").write_bytes(
        render_photos(tmp_path / "nf", n=1, f35=None)[0].read_bytes())  # no EXIF focal
    files = {p.name: p for p in sorted((tmp_path / "in").iterdir())}
    bundle = load_bundle(files, {"capture_hints": {"hfov_deg": 80}}, kind="photo_set")
    assert bundle.is_photo_set and bundle.video is None and len(bundle.photos) == 4
    seen = []
    kfs, stats = select_photo_keyframes(bundle, tmp_path / "kf", progress=lambda p, m: seen.append(p))
    assert [k.idx for k in kfs] == [0, 1, 2, 3] and seen[-1] == 1.0
    for key in ("analysed", "blurry_rejected", "tracking_rejected", "dark_frames", "keyframes", "median_sharpness",
                "used_poses"):
        assert key in stats
    assert stats["focal_source"] == {"exif": 3, "hint": 1, "default": 0}
    for k in kfs:
        assert k.T_wc is None and k.size == (640, 480)
        raw = k.path.read_bytes()
        assert b"Exif" not in raw[:4096]  # re-encoded: no EXIF, no GPS
        with Image.open(k.path) as im:
            assert len(im.getexif()) == 0
    # the sideways photo comes out upright and matches the upright reference
    ref = cv2.imread(str(plain[1]))
    diff = np.abs(kfs[1].image().astype(int) - ref.astype(int)).mean()
    assert diff < 6, diff
    # intrinsics: EXIF 35 mm focal → f = f35 · diagonal / 43.27; the photo without EXIF uses the 80° hint
    f_exif = F35 * math.hypot(640, 480) / FILM_DIAGONAL_MM
    assert abs(kfs[0].K[0, 0] - f_exif) < 1e-6 and abs(kfs[0].K[0, 2] - 320) < 1e-6
    assert abs(kfs[3].K[0, 0] - 320 / math.tan(math.radians(40))) < 1e-6


def test_photo_keyframes_reduce_large_photos(tmp_path):
    from PIL import Image

    from app.pipeline.bundle import CaptureBundle
    from app.pipeline.frames import MAX_SIDE, decode_photo, select_photo_keyframes

    p = tmp_path / "photo_0001.jpg"
    rng = np.random.default_rng(0)
    Image.fromarray(rng.integers(0, 255, (3000, 4000, 3), dtype=np.uint8)).save(p, "JPEG", quality=80)
    small = decode_photo(p, max_side=640)
    assert small is not None and max(small.shape[:2]) == 1000  # decoded at 1/4 straight from the DCT
    kfs, _ = select_photo_keyframes(CaptureBundle(photos=[p], kind="photo_set"), tmp_path / "kf")
    assert kfs[0].size == (MAX_SIDE, 960)
    # default intrinsics: a 66° field of view across the long side
    from app.pipeline.frames import default_K

    K = default_K(480, 640)
    assert abs(K[0, 0] - 320 / math.tan(math.radians(33))) < 1e-9 and K[0, 2] == 240


def test_photo_set_runs_through_the_pipeline(client, headers, space, photos):
    """Six photos turning on the spot: whatever the reconstruction concludes, the run ends cleanly with a Lab
    verdict (works/partial with a twin, or failed with next steps for photo sets)."""
    h = headers["technician"]
    scan_id = create_photo_scan(client, h, space["id"], photos).json()["scan"]["id"]
    upload_all(client, h, scan_id, photos)
    assert client.post(f"/api/v1/scans/{scan_id}/complete", headers=h).status_code == 200
    drain_jobs()
    scan = client.get(f"/api/v1/scans/{scan_id}", headers=h).json()
    assert scan["status"] in ("review", "failed"), scan
    lab = client.get(f"/api/v1/scans/{scan_id}/lab", headers=h).json()
    st = {s["name"]: s for s in lab["stages"]}
    assert st["ingest"]["status"] == "done" and st["keyframes"]["status"] == "done"
    assert st["ingest"]["summary"].startswith("6 photos")
    assert st["keyframes"]["metrics"]["kept"] == 6
    assert lab["input"]["kind"] == "photo_set" and len(lab["input"]["photos"]) == 6
    v = lab["verdict"]
    assert v is not None and scan["lab_verdict"]["level"] == v["level"]
    if scan["status"] == "failed":
        assert v["level"] == "failed" and v["next_steps"]
        assert any("overlapping photos" in s for s in v["next_steps"])
        assert any(s["status"] == "failed" for s in lab["stages"])
        assert all(s["status"] != "pending" and s["status"] != "running" for s in lab["stages"])
    else:
        assert v["level"] in ("works", "partial") and lab["twin_id"] == scan["twin_id"]


# ------------------------------------------------------------------------------------------- plain / browser videos
def _write_video(path: Path, w: int = 480, h: int = 360, n: int = 30, fourcc: str = "mp4v", fps: float = 10.0) -> None:
    """Landscape test video whose left half is red, so its orientation can be told apart."""
    import cv2

    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*fourcc), fps, (w, h))
    assert vw.isOpened()
    rng = np.random.default_rng(0)
    for i in range(n):
        img = rng.integers(0, 255, (h, w, 3), dtype=np.uint8) // 2
        img[:, : w // 2, 2] = 255
        img[:, : w // 2, :2] = 0
        vw.write(img)
    vw.release()


def _set_rotation_90(path: Path) -> None:
    """What a phone writes for a portrait video: the track header's display matrix rotates the frames 90°."""
    import struct

    data = bytearray(path.read_bytes())
    i = data.find(b"tkhd")
    assert i > 0
    off = i + 4 + 4 + (32 if data[i + 4] == 1 else 20) + 8 + 8  # version/flags, times + ids, reserved, layer..volume
    struct.pack_into(">9I", data, off, 0, 0x00010000, 0, 0xFFFF0000, 0, 0, 0, 0, 0x40000000)
    path.write_bytes(data)


def test_plain_video_is_decoded_upright_but_ar_capture_keeps_sensor_axes(tmp_path):
    from app.pipeline.bundle import load_bundle
    from app.pipeline.frames import select_keyframes

    video = tmp_path / "video.mp4"
    _write_video(video)
    _set_rotation_90(video)
    plain = load_bundle({"video.mp4": video}, None, kind="video_upload")
    assert plain.orientation_auto and plain.video_size == (360, 480) and plain.frame_count == 30
    kfs, _ = select_keyframes(plain, tmp_path / "kf")
    img = kfs[0].image()
    assert img.shape[:2] == (480, 360)  # portrait, as the phone showed it
    assert img[:40, :, 2].mean() > 200 and img[-40:, :, 2].mean() < 200  # the red half is now on top
    assert abs(kfs[0].K[0, 0] - 240 / math.tan(math.radians(33))) < 1e-6  # 66° across the long side
    # an AR capture (device poses) keeps the sensor orientation its intrinsics refer to
    pose = np.eye(4).flatten(order="F").tolist()
    (tmp_path / "frames.jsonl").write_text(
        "\n".join(f'{{"i": {i}, "pose": {pose}, "intrinsics": [400, 400, 240, 180], "image_size": [480, 360]}}'
                  for i in range(30)) + "\n")
    ar = load_bundle({"video.mp4": video, "frames.jsonl": tmp_path / "frames.jsonl"},
                     {"pose_convention": "opencv", "pose_layout": "column_major_4x4"}, kind="phone_capture")
    assert not ar.orientation_auto and ar.video_size == (480, 360) and ar.has_poses


class _HeaderlessWebM:
    """What OpenCV reports for a MediaRecorder WebM: fps 1000 and a garbage frame count; timestamps are fine."""

    def __init__(self, n: int, step_ms: float) -> None:
        self.n, self.step, self.i = n, step_ms, 0

    def get(self, prop):
        import cv2

        return {cv2.CAP_PROP_FRAME_WIDTH: 640, cv2.CAP_PROP_FRAME_HEIGHT: 480, cv2.CAP_PROP_FPS: 1000.0,
                cv2.CAP_PROP_FRAME_COUNT: -9.223372036854776e18,
                cv2.CAP_PROP_POS_MSEC: (self.i - 1) * self.step}[prop]

    def grab(self) -> bool:
        if self.i >= self.n:
            return False
        self.i += 1
        return True


def test_browser_webm_without_duration_is_measured():
    from app.pipeline.bundle import video_info

    info = video_info(_HeaderlessWebM(240, 1000 / 24), max_seconds=1200)
    assert info["counted"] and info["frames"] == 240 and abs(info["fps"] - 24) < 0.01
    assert abs(info["duration_s"] - 10.0) < 0.1
    first_read = _HeaderlessWebM(239, 1000 / 24)
    first_read.i = 1  # the probe already decoded one frame
    assert video_info(first_read, consumed=1)["frames"] == 239
    # a very long recording stops counting at the limit instead of decoding everything
    long = video_info(_HeaderlessWebM(100_000, 40.0), max_seconds=60)
    assert long["frames"] < 1600 and long["duration_s"] > 60


def test_webm_video_upload_is_accepted(client, headers, space, tmp_path):
    h = headers["technician"]
    video = tmp_path / "video.webm"
    _write_video(video, 640, 360, n=60, fourcc="VP80")
    r = client.post(f"/api/v1/spaces/{space['id']}/scans", json={
        "kind": "video_upload", "owner_consent": True, "capture_hints": {"source": "browser"},
        "files": [{"name": "video.webm", "size": video.stat().st_size}]}, headers=h)
    assert r.status_code == 201, r.text
    scan_id = r.json()["scan"]["id"]
    upload_all(client, h, scan_id, [video])
    r = client.post(f"/api/v1/scans/{scan_id}/complete", headers=h)
    assert r.status_code == 200, r.text
    v = r.json()["quality"]["video"]
    assert (v["width"], v["height"], v["frames"]) == (640, 360, 60) and abs(v["duration_s"] - 6.0) < 0.2
    client.post(f"/api/v1/scans/{scan_id}/cancel", headers=h)
