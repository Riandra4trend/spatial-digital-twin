"""Real-sample foundation: catalog, resumable downloads, TUM RGB-D conversion, photo extraction, ground truth/ATE.

The TUM tests run on a miniature TUM sequence rendered with ``app.pipeline.synthetic`` (z-up plan world like the
TUM motion-capture world, OpenCV camera axes like TUM poses, z-depth like TUM depth), so every expected value is
known exactly. No test touches the network: downloads go to a local HTTP server that speaks Range.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import socket
import tarfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pytest

from app.config import get_settings
from app.pipeline.geometry3d import Y_UP_TO_Z_UP
from app.samples import catalog, fetch, tum

TS0 = 1305031910.0
K_SMALL = (131.25, 131.25, 79.875, 59.875)  # TUM's ROS-default K for 640x480, scaled to 160x120
W, H = 160, 120


# ----------------------------------------------------------------------------------------- fabricated TUM sequence
def _write_tum_sequence(root: Path) -> dict:
    """A 3 s TUM-format sequence: 100 Hz ground truth with jittered stamps, ~33 Hz colour, depth 6 ms later."""
    import cv2
    from scipy.spatial.transform import Rotation

    from app.pipeline.synthetic import default_scene, render, trajectory

    (root / "rgb").mkdir(parents=True)
    (root / "depth").mkdir()
    scene = default_scene()
    rng = np.random.default_rng(7)
    n_gt = 301
    gt_ts = TS0 + np.arange(n_gt) * 0.01 + rng.uniform(-0.002, 0.002, n_gt)
    poses = trajectory(scene, n_gt, loops=0.25)  # T_wc, OpenCV camera axes, z-up world: exactly TUM's convention
    K = np.array([[K_SMALL[0], 0, K_SMALL[2]], [0, K_SMALL[1], K_SMALL[3]], [0, 0, 1.0]])
    gt_lines = ["# ground truth trajectory", "# timestamp tx ty tz qx qy qz qw"]
    for ts, T in zip(gt_ts, poses):
        q = Rotation.from_matrix(T[:3, :3]).as_quat()
        gt_lines.append(" ".join(f"{v:.9f}" for v in (ts, *T[:3, 3], *q)))
    gt_lines.append("this line is malformed and must be skipped")
    (root / "groundtruth.txt").write_text("\n".join(gt_lines) + "\n", encoding="utf-8")
    rgb_lines = ["# color images", "# timestamp filename"]
    depth_lines = ["# depth maps", "# timestamp filename"]
    frames = {}
    rgb_idx = list(range(5, n_gt - 5, 3))
    for k, j in enumerate(rgb_idx):
        ts = float(gt_ts[j])
        img, z = render(scene, K, poses[j], W, H)
        name = f"{ts:.6f}"
        cv2.imwrite(str(root / "rgb" / f"{name}.png"), img)
        rgb_lines.append(f"{name} rgb/{name}.png")
        frames[name] = {"T_plan": poses[j], "depth_m": z, "ts": float(name)}
        if k == 10:
            continue  # this colour frame has no depth within 20 ms
        dname = f"{ts + (0.031 if k == 11 else 0.006):.6f}"  # k == 11: depth 31 ms late -> not associated
        raw = np.clip(np.round(z * 5000.0), 0, 65535).astype(np.uint16)
        cv2.imwrite(str(root / "depth" / f"{dname}.png"), raw)
        depth_lines.append(f"{dname} depth/{dname}.png")
    (root / "rgb.txt").write_text("\n".join(rgb_lines) + "\n", encoding="utf-8")
    (root / "depth.txt").write_text("\n".join(depth_lines) + "\n", encoding="utf-8")
    return {"frames": frames, "gt_ts": gt_ts, "poses": poses, "no_depth": {list(frames)[10], list(frames)[11]}}


@pytest.fixture(scope="module")
def tum_seq(tmp_path_factory) -> tuple[Path, dict]:
    root = tmp_path_factory.mktemp("tum") / "rgbd_dataset_test_room"
    truth = _write_tum_sequence(root)
    return root, truth


@pytest.fixture(scope="module")
def converted(tum_seq, tmp_path_factory) -> tuple[Path, dict]:
    root, _ = tum_seq
    out = tmp_path_factory.mktemp("bundle")
    report = tum.convert_tum_rgbd(root, out, fps=10, intrinsics=K_SMALL)
    return out, report


def _lines(folder: Path) -> list[dict]:
    return [json.loads(ln) for ln in (folder / "frames.jsonl").read_text(encoding="utf-8").splitlines() if ln]


def test_converter_writes_a_valid_capture_bundle(converted, tum_seq):
    out, report = converted
    _, truth = tum_seq
    from app.pipeline.bundle import load_bundle
    from app.services.uploads import validate_depth_zip, validate_frames_jsonl, validate_manifest

    assert {p.name for p in out.iterdir()} >= {"video.mp4", "frames.jsonl", "depth.zip", "manifest.json",
                                                "conversion.json"}
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert validate_manifest(manifest) == []
    assert manifest["pose_convention"] == "opencv" and manifest["depth"]["source"] == "structured_light"
    assert manifest["video"]["codec"] == "mp4v" and manifest["source"]["license"] == "CC-BY-4.0"
    assert validate_frames_jsonl(out / "frames.jsonl")["malformed"] == 0
    validate_depth_zip(out / "depth.zip")

    lines = _lines(out)
    assert 28 <= len(lines) <= 31  # ~3 s at 10 fps, the sharpest colour frame of every 0.1 s slot
    assert [r["i"] for r in lines] == list(range(len(lines)))  # every encoded frame has its line
    assert report["frames"] == len(lines) and report["with_pose"] == len(lines)
    assert report["world_up_source"] == "+z" and report["undistorted"] is False

    bundle = load_bundle({n: out / n for n in tum.BUNDLE_FILES}, manifest)
    try:
        assert bundle.has_poses and bundle.has_depth
        assert bundle.frame_count == len(lines) and bundle.video_size == (W, H)
        plan_to_ar = np.linalg.inv(Y_UP_TO_Z_UP)
        n_depth = 0
        for fm, rec in zip(bundle.frames, lines):
            name = f"{rec['ts']:.6f}"
            exp = truth["frames"][name]
            assert np.allclose(fm.T_wc, plan_to_ar @ exp["T_plan"], atol=1e-5), name
            assert np.allclose(fm.K, [[K_SMALL[0], 0, K_SMALL[2]], [0, K_SMALL[1], K_SMALL[3]], [0, 0, 1]])
            if name in truth["no_depth"]:
                assert fm.depth is None
                continue
            depth, conf = bundle.read_depth(fm)
            ok = np.isfinite(depth)
            assert ok.mean() > 0.99
            assert np.abs(depth[ok] - exp["depth_m"][ok]).max() < 0.0012  # 1/5000 m units -> whole mm
            d = exp["depth_m"]
            assert (conf[d < 2.4] == 2).all() and (conf[(d > 2.6) & (d < 3.9)] == 1).all() and (conf[d > 4.1] == 0).all()
            n_depth += 1
        assert n_depth == report["with_depth"] == len(lines) - len(truth["no_depth"] & {f"{r['ts']:.6f}" for r in lines})
    finally:
        bundle.close()
    # up-axis / scale self-check: the synthetic eye height is 1.4 +- 0.05 m over a floor at 0
    assert abs(report["floor_y_m"]) < 0.03
    assert 1.3 < report["camera_height_m"]["median"] < 1.5
    check = tum.verify_bundle(out)
    assert check["has_poses"] and check["has_depth"] and 1.3 < check["camera_height_m"]["median"] < 1.5
    assert check["camera_down_mean"][1] < -0.5


def test_converter_streams_archives_in_any_member_order(tum_seq, converted, tmp_path):
    root, _ = tum_seq
    out, _ = converted
    members = sorted(root.rglob("*"))
    random.Random(1).shuffle(members)  # depth before colour, index files anywhere: like the real fr1 archive
    tgz = tmp_path / "seq.tgz"
    with tarfile.open(tgz, "w:gz") as tf:
        for p in members:
            if p.is_file():
                tf.add(p, arcname=f"{root.name}/{p.relative_to(root).as_posix()}")
    out2 = tmp_path / "from_tgz"
    report = tum.convert_tum_rgbd(tgz, out2, fps=10, intrinsics=K_SMALL)
    assert report["frames"] == len(_lines(out))
    assert (out2 / "frames.jsonl").read_text() == (out / "frames.jsonl").read_text()
    with zipfile.ZipFile(out / "depth.zip") as a, zipfile.ZipFile(out2 / "depth.zip") as b:
        assert a.namelist() == b.namelist()
        assert all(a.read(n) == b.read(n) for n in a.namelist())
    # a folder holding the archive resolves to it; max_frames keeps the first frames (>= 10 posed ones needed)
    first = tum.convert_tum_rgbd(tmp_path, tmp_path / "first12", fps=10, max_frames=12, intrinsics=K_SMALL)
    assert first["frames"] == 12 and _lines(tmp_path / "first12") == _lines(out)[:12]
    with pytest.raises(tum.ConversionError, match="covered by the ground truth"):
        tum.convert_tum_rgbd(tgz, tmp_path / "first5", fps=10, max_frames=5, intrinsics=K_SMALL)


def test_converter_detects_the_up_axis(tum_seq, converted, tmp_path):
    """The same trajectory in a y-up mocap world gives the same bundle poses."""
    root, truth = tum_seq
    out, _ = converted
    from scipy.spatial.transform import Rotation

    to_yup = np.linalg.inv(Y_UP_TO_Z_UP)
    lines = []
    for ts, T in zip(truth["gt_ts"], truth["poses"]):
        Ty = to_yup @ T
        q = Rotation.from_matrix(Ty[:3, :3]).as_quat()
        lines.append(" ".join(f"{v:.9f}" for v in (ts, *Ty[:3, 3], *q)))
    gt = tmp_path / "gt_yup.txt"
    gt.write_text("\n".join(lines), encoding="utf-8")
    report = tum.convert_tum_rgbd(root, tmp_path / "yup", fps=10, intrinsics=K_SMALL, groundtruth=gt)
    assert report["world_up_source"] == "+y"
    for a, b in zip(_lines(out), _lines(tmp_path / "yup")):
        assert np.allclose(a["pose"], b["pose"], atol=1e-5)
    np.testing.assert_allclose(tum.up_rotation("+z"), to_yup[:3, :3], atol=1e-12)


def test_converter_rejects_unusable_input(tum_seq, tmp_path):
    root, _ = tum_seq
    with pytest.raises(tum.ConversionError):
        tum.convert_tum_rgbd(tmp_path / "missing", tmp_path / "o1")
    bare = tmp_path / "no_gt"
    (bare / "rgb").mkdir(parents=True)
    for p in sorted((root / "rgb").glob("*.png"))[:20]:
        (bare / "rgb" / p.name).write_bytes(p.read_bytes())
    with pytest.raises(tum.ConversionError, match="groundtruth"):
        tum.convert_tum_rgbd(bare, tmp_path / "o2", intrinsics=K_SMALL)


def test_extract_video_and_photos_from_a_folder_and_a_video(tum_seq, tmp_path):
    import cv2
    from PIL import Image

    root, truth = tum_seq
    res = tum.extract_video_and_photos(root, tmp_path / "x", n_photos=5, intrinsics=K_SMALL, avoid_people=False)
    n = len(truth["frames"])
    assert res["frames"] == n and res["timestamps"] == "exact" and res["people_check"] is None
    cap = cv2.VideoCapture(str(tmp_path / "x" / "video.mp4"))
    count = 0
    while cap.read()[0]:
        count += 1
    cap.release()
    assert count == n
    photos = res["photos"]
    assert [p["name"] for p in photos] == [f"photo_{k:04d}.jpg" for k in range(1, 6)]
    assert [p["frame"] for p in photos] == sorted(p["frame"] for p in photos)
    stamps = sorted(v["ts"] for v in truth["frames"].values())
    for p in photos:
        assert p["ts"] == pytest.approx(stamps[p["frame"]])
        img = Image.open(tmp_path / "x" / "photos" / p["name"])
        assert img.size == (W, H)
        exif = img.getexif().get_ifd(0x8769)
        assert exif[0xA405] == round(K_SMALL[0] * 43.27 / np.hypot(W, H)) == 28  # FocalLengthIn35mmFilm
        assert exif[0x9003].startswith("2011:05:10")  # DateTimeOriginal from the TUM timestamp (UTC)
    assert json.loads((tmp_path / "x" / "extract.json").read_text())["f35_mm"] == 28

    # a plain video (like ...-rgb.avi) with an rgb.txt for the frame timestamps
    video = tmp_path / "walk.avi"
    vw = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 30.0, (W, H))
    for p in sorted((root / "rgb").glob("*.png")):
        vw.write(cv2.imread(str(p)))
    vw.release()
    res2 = tum.extract_video_and_photos(video, tmp_path / "y", n_photos=4, timestamps=root / "rgb.txt",
                                        intrinsics=K_SMALL, avoid_people=False)
    assert res2["frames"] == n and res2["fps"] == 30.0 and len(res2["photos"]) == 4
    assert all(p["ts"] == pytest.approx(stamps[p["frame"]]) for p in res2["photos"])


def test_pick_photos_spreads_along_motion_and_avoids_frames():
    sharp = np.ones(100)
    sharp[[5, 15, 25]] = 5.0
    motion = np.ones(100)
    picks = tum.pick_photos(sharp, motion, 10)
    assert len(picks) == 10 and picks[:3] == [5, 15, 25]
    assert np.all(np.diff(picks) >= 5)  # one per stretch of ~10 frames
    # all the motion happens in the second half: so do the photos
    motion2 = np.r_[np.zeros(50), np.ones(50)]
    assert min(tum.pick_photos(np.ones(100), motion2, 5)) >= 49
    avoid = np.zeros(100, bool)
    avoid[[5, 15]] = True
    picks = tum.pick_photos(sharp, motion, 10, avoid=avoid)
    assert 5 not in picks and 15 not in picks and 25 in picks
    assert tum.pick_photos(np.ones(3), np.ones(3), 10) == [0, 1, 2]
    head = tum.blur_heads(np.full((100, 100, 3), 128, np.uint8), [[10, 10, 60, 90]])
    assert head.shape == (100, 100, 3)


# ----------------------------------------------------------------------------------------- ground truth helpers
def test_groundtruth_parsing_interpolation_and_ate():
    from scipy.spatial.transform import Rotation

    text = "\n".join([
        "# timestamp tx ty tz qx qy qz qw",
        "10.0 0 0 0 0 0 0 1",
        "10.0 9 9 9 0 0 0 1",          # duplicate stamp: dropped
        "garbage",
        "10.1 1 0 0 0 0 0.7071068 0.7071068",
        "10.5 2 0 0 0 0 0.7071068 0.7071068",  # 0.4 s gap
    ])
    traj = tum.parse_groundtruth(text)
    assert len(traj) == 3 and traj.ts.tolist() == [10.0, 10.1, 10.5]
    T, ok = tum.interpolate_poses(traj, [10.0, 10.05, 10.1, 10.3, 9.9, 10.6])
    assert ok.tolist() == [True, True, True, False, False, False]
    np.testing.assert_allclose(T[1, :3, 3], [0.5, 0, 0], atol=1e-9)
    assert Rotation.from_matrix(T[1, :3, :3]).magnitude() == pytest.approx(np.pi / 4, abs=1e-6)  # slerp midpoint
    np.testing.assert_allclose(T[2, :3, 3], [1, 0, 0], atol=1e-9)
    assert np.isnan(T[3]).all()
    T2, ok2 = tum.interpolate_poses(traj, [10.3], max_gap=0.5)
    assert ok2[0] and T2[0, 0, 3] == pytest.approx(1.5)

    rng = np.random.default_rng(0)
    gt = rng.uniform(-2, 2, (60, 3))
    R = Rotation.from_euler("zyx", [30, 10, -5], degrees=True).as_matrix()
    est = (gt @ R.T) * 0.8 + [3, -1, 2] + rng.normal(0, 0.01, gt.shape)  # 20 % too small, arbitrary frame
    res = tum.ate(est, gt)
    assert res["frames"] == 60 and res["ate_rmse_m"] < 0.03 and res["ate_median_m"] <= res["ate_max_m"]
    assert res["scale_error_pct"] == pytest.approx(-20, abs=1.0)
    assert tum.ate(gt, gt)["ate_rmse_m"] == pytest.approx(0, abs=1e-9)
    assert tum.ate(gt + 1.0, gt, with_scale=False)["ate_rmse_m"] == pytest.approx(0, abs=1e-9)
    with pytest.raises(ValueError):
        tum.ate(gt[:, :2], gt[:, :2])

    traj2 = tum.Trajectory(ts=np.arange(60) * 0.1, t=gt, q=np.tile([0, 0, 0, 1.0], (60, 1)))
    err = tum.trajectory_error(np.arange(60) * 0.1 + 0.0001, gt * 2.0, traj2)
    assert err["frames"] == 59 and err["frames_total"] == 60  # the last camera is past the ground truth
    assert err["scale_error_pct"] == pytest.approx(100, abs=0.5) and err["ate_rmse_m"] < 0.01


def test_packaged_fr1_room_timestamps():
    ts = tum.fr1_room_rgb_timestamps()
    assert len(ts) == 1362 and ts[0] == 1305031910.765238 and ts[-1] == 1305031956.136924
    assert np.all(np.diff(ts) > 0)


# ----------------------------------------------------------------------------------------- catalog
def test_catalog_is_complete_and_consistent():
    from app.pipeline.licenses import REGISTER, assert_commercial

    assert set(catalog.SAMPLES) == {"tum-office-rgbd", "tum-office-video", "tum-office-photos", "cctv-tum-office",
                                    "cctv-intel-studio", "cctv-intel-aisle"}
    for s in catalog.SAMPLES.values():
        assert s.title and s.description and s.attribution and s.licence == "CC-BY-4.0"
        assert s.licence_url.startswith("https://") and s.source_url.startswith("https://")
        assert s.kind in ("rgbd_scan", "video", "photos", "cctv")
        assert (s.scan_kind is None) == (s.kind == "cctv")
        assert s.scan_kind in (None, "phone_capture", "video_upload", "photo_set")
        assert all(u in catalog.SAMPLES for u in s.uses)
        assert catalog.download_size(s.id) > 0
        assert s.files or s.uses
        for f in s.files:
            assert f.size > 0 and f.urls and all(u.startswith("https://") for u in f.urls)
            assert f.sha256 is None or re.fullmatch(r"[0-9a-f]{64}", f.sha256)
            assert not re.search(r"vtest|pexels", " ".join(f.urls), re.I)  # not openly licensed
            assert "/" not in f.name and "\\" not in f.name
    assert catalog.sample_files("tum-office-photos") == catalog.sample_files("tum-office-video")
    assert catalog.download_size("tum-office-rgbd") == 782_381_450
    assert catalog.SAMPLES["tum-office-photos"].params["n_photos"] == 36

    assert set(catalog.MODELS) == {"yolox-s", "yolox-tiny", "yunet", "depth-anything-v2-small-metric-indoor"}
    for m in catalog.MODELS.values():
        assert m.id in REGISTER and REGISTER[m.id]["commercial"] is True
        assert_commercial(m.id)
        assert m.file.sha256 and re.fullmatch(r"[0-9a-f]{64}", m.file.sha256)
        assert m.licence in ("Apache-2.0", "MIT") and m.purpose and m.attribution
        assert not any("raw.githubusercontent.com/opencv/opencv_zoo" in u for u in m.file.urls)  # LFS pointers
    assert catalog.MODELS["yolox-s"].file.sha256.startswith("c5c2d13e59ae")
    assert catalog.MODELS["yolox-s"].file.name == "object_detection_yolox_2022nov.onnx"
    assert [m.id for m in catalog.MODELS.values() if m.optional] == ["yolox-tiny"]
    for nc in ("depth-anything-v2-base", "depth-anything-v2-large"):
        assert REGISTER[nc] == {"license": "CC-BY-NC-4.0", "commercial": False}
    with pytest.raises(KeyError):
        catalog.get_sample("nope")


# ----------------------------------------------------------------------------------------- downloads
class _State:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.requests: list[tuple[str, str | None]] = []
        self.drop_after: dict[str, int] = {}
        self.ignore_range = False


@pytest.fixture()
def http_server():
    state = _State()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args) -> None:  # keep the test output clean
            pass

        def do_GET(self) -> None:  # noqa: N802 - http.server API
            rng = self.headers.get("Range")
            state.requests.append((self.path, rng))
            data = state.files.get(self.path)
            if data is None:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start = 0
            if rng and not state.ignore_range:
                start = int(re.fullmatch(r"bytes=(\d+)-", rng).group(1))
                if start >= len(data):
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(data)}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
            else:
                self.send_response(200)
            body = data[start:]
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            cut = state.drop_after.pop(self.path, None)
            if cut is not None:  # simulate a dropped connection half-way
                self.wfile.write(body[:cut])
                self.wfile.flush()
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", state
    finally:
        srv.shutdown()
        srv.server_close()


def _blob(n: int, seed: int = 0) -> bytes:
    return np.random.default_rng(seed).integers(0, 256, n, dtype=np.uint8).tobytes()


def test_download_verifies_and_reports_progress(http_server, tmp_path):
    base, state = http_server
    data = _blob(700_000)
    state.files["/a.bin"] = data
    f = catalog.RemoteFile("a.bin", (f"{base}/a.bin",), len(data), hashlib.sha256(data).hexdigest())
    seen: list[tuple[int, int | None]] = []
    dest = fetch.download(f, tmp_path / "a.bin", progress=lambda d, t: seen.append((d, t)), backoff_s=0)
    assert dest.read_bytes() == data and not (tmp_path / "a.bin.part").exists()
    assert seen[-1] == (len(data), len(data)) and all(a[0] <= b[0] for a, b in zip(seen, seen[1:]))
    record = json.loads((tmp_path / fetch.RECORD).read_text())
    assert record["a.bin"]["sha256"] == f.sha256
    n = len(state.requests)
    assert fetch.download(f, dest, backoff_s=0) == dest and len(state.requests) == n  # verified: no request
    assert fetch.verify(f, dest)
    dest.write_bytes(_blob(len(data), seed=1))  # same size, different bytes: the record no longer applies
    assert not fetch.verify(f, dest)


def test_download_resumes_a_partial_file(http_server, tmp_path):
    base, state = http_server
    data = _blob(500_000, seed=2)
    state.files["/b.bin"] = data
    f = catalog.RemoteFile("b.bin", (f"{base}/b.bin",), len(data), hashlib.sha256(data).hexdigest())
    (tmp_path / "b.bin.part").write_bytes(data[:200_000])
    fetch.download(f, tmp_path / "b.bin", backoff_s=0)
    assert (tmp_path / "b.bin").read_bytes() == data
    assert state.requests == [("/b.bin", "bytes=200000-")]


def test_download_survives_a_dropped_connection(http_server, tmp_path):
    base, state = http_server
    data = _blob(900_000, seed=3)
    state.files["/c.bin"] = data
    state.drop_after["/c.bin"] = 300_000
    f = catalog.RemoteFile("c.bin", (f"{base}/c.bin",), len(data), hashlib.sha256(data).hexdigest())
    fetch.download(f, tmp_path / "c.bin", backoff_s=0)
    assert (tmp_path / "c.bin").read_bytes() == data
    assert len(state.requests) == 2 and state.requests[0][1] is None
    resumed_at = int(state.requests[1][1].removeprefix("bytes=").rstrip("-"))
    assert 0 < resumed_at <= 300_000  # continued from the partial file instead of starting over


def test_download_rejects_a_checksum_mismatch(http_server, tmp_path):
    base, state = http_server
    data = _blob(50_000, seed=4)
    state.files["/d.bin"] = data
    f = catalog.RemoteFile("d.bin", (f"{base}/d.bin",), len(data), "0" * 64)
    with pytest.raises(fetch.FetchError, match="checksum mismatch"):
        fetch.download(f, tmp_path / "d.bin", backoff_s=0)
    assert not (tmp_path / "d.bin").exists() and not (tmp_path / "d.bin.part").exists()
    # a stale partial file that does not belong to the download is retried once from scratch
    good = catalog.RemoteFile("d.bin", f.urls, len(data), hashlib.sha256(data).hexdigest())
    (tmp_path / "d.bin.part").write_bytes(b"x" * 10_000)
    fetch.download(good, tmp_path / "d.bin", backoff_s=0)
    assert (tmp_path / "d.bin").read_bytes() == data
    assert [r[1] for r in state.requests[-2:]] == ["bytes=10000-", None]


def test_download_restarts_when_range_is_ignored_and_uses_mirrors(http_server, tmp_path):
    base, state = http_server
    data = _blob(80_000, seed=5)
    state.files["/mirror/e.bin"] = data
    state.ignore_range = True
    f = catalog.RemoteFile("e.bin", (f"{base}/missing/e.bin", f"{base}/mirror/e.bin"), len(data),
                           hashlib.sha256(data).hexdigest())
    (tmp_path / "e.bin.part").write_bytes(data[:30_000])
    fetch.download(f, tmp_path / "e.bin", backoff_s=0)
    assert (tmp_path / "e.bin").read_bytes() == data
    assert [r[0] for r in state.requests] == ["/missing/e.bin", "/mirror/e.bin"]
    with pytest.raises(fetch.FetchError, match="HTTP 404"):
        fetch.download(catalog.RemoteFile("x.bin", (f"{base}/nope",), 10, None), tmp_path / "x.bin", backoff_s=0)


@pytest.fixture()
def local_tum(monkeypatch, tum_seq):
    root, _ = tum_seq
    monkeypatch.setenv("SDT_SAMPLES_LOCAL_TUM", str(root.parent))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


def test_local_tum_copy_stands_in_for_the_download(local_tum):
    status = fetch.sample_status("tum-office-rgbd")
    assert status["fetched"] and status["files"][0]["local_copy"] and status["missing_bytes"] == 0
    got = fetch.fetch_sample("tum-office-rgbd")  # no network: the extracted folder is used as is
    assert got == {catalog.TUM_TGZ.name: local_tum}
    video = fetch.sample_status("tum-office-video")  # its movie and ground truth are not in the local copy
    assert not video["fetched"] and video["missing_bytes"] == catalog.download_size("tum-office-video")
    assert fetch.sample_status("tum-office-photos")["files"] == video["files"]
    assert fetch.model_path("yolox-s", Path(local_tum)) is None
