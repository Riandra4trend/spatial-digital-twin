"""CPU structure-from-motion (``reconstruction.sfm_cpu``), stereo densification on recovered poses and the
reconstruction method selection.

Ground truth comes from the synthetic room renderer: a slowed walkthrough (one loop, gentle yaw sway) rendered
with a 60° lens while the keyframes carry the generic 66° guess (so the focal self-calibration is exercised), and
an unordered photo set with EXIF-style focal lengths and some portrait photos.
"""
from __future__ import annotations

import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app.jobs.queue import JobCancelled
from app.pipeline import synthetic
from app.pipeline.bundle import PipelineError
from app.pipeline.frames import Keyframe, default_K
from app.pipeline.geometry3d import umeyama
from app.pipeline.reconstruction import select
from app.pipeline.reconstruction.sfm_cpu import reconstruct_sfm_cpu
from app.pipeline.reconstruction.stereo import stereo_depth

W, H = 400, 300
TRUE_HFOV = 60.0


def _write(path: Path, img: np.ndarray) -> None:
    import cv2

    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, 95])


def _ate(rec, truth: dict[int, np.ndarray]) -> tuple[float, float, float]:
    """(ATE RMSE after a Sim(3) fit, the same relative to the trajectory spread, Sim(3) scale)."""
    est = np.array([v.T_wc[:3, 3] for v in rec.views])
    ref = np.array([truth[v.kf.idx][:3, 3] for v in rec.views])
    s, _, _, rms = umeyama(est, ref)
    spread = float(np.sqrt(np.mean(np.sum((ref - ref.mean(0)) ** 2, axis=1))))
    return rms, rms / spread, s


@pytest.fixture(scope="module")
def walk(tmp_path_factory) -> tuple[list[Keyframe], dict[int, np.ndarray]]:
    scene = synthetic.default_scene()
    poses = synthetic.trajectory(scene, 36, loops=1.0, yaw_amplitude_deg=30.0, pitch_amplitude_deg=12.0,
                                 tight_loop=False)
    f = (W / 2) / math.tan(math.radians(TRUE_HFOV) / 2)
    K_true = np.array([[f, 0, W / 2], [0, f, H / 2], [0, 0, 1.0]])
    out = tmp_path_factory.mktemp("walk")
    kfs, truth = [], {}
    for i, T in enumerate(poses):
        img, _ = synthetic.render(scene, K_true, T, W, H)
        _write(out / f"kf_{i:06d}.jpg", img)
        kfs.append(Keyframe(idx=i, t=i / 4, path=out / f"kf_{i:06d}.jpg", size=(W, H), K=default_K(W, H), T_wc=None,
                            sharpness=100.0))
        truth[i] = T
    return kfs, truth


@pytest.fixture(scope="module")
def walk_rec(walk, tmp_path_factory):
    kfs, _ = walk
    calls: list[float] = []
    rec = reconstruct_sfm_cpu(kfs, {}, tmp_path_factory.mktemp("walk_work"), lambda p, m=None: calls.append(p),
                              ordered=True, max_dense_views=14)
    return rec, calls


def test_video_walk_registers_and_matches_ground_truth(walk, walk_rec):
    kfs, truth = walk
    rec, calls = walk_rec
    d = rec.diagnostics
    assert rec.method == "sfm_cpu" and rec.world == "arbitrary"
    assert rec.metric is False and rec.scale_source == "unknown"
    assert d["registered"] >= 0.9 * len(kfs), d
    for key in ("registered", "total", "points", "reproj_rms_px", "focal_px", "pairs_verified", "prescale",
                "method_detail"):
        assert key in d
    assert d["reproj_rms_px"] < 1.5
    rms, rel, scale = _ate(rec, truth)
    assert rel < 0.02, (rms, rel)
    # pre-scaled to about metres by the camera-height prior (true eye height 1.4 m vs the 1.35 m prior)
    assert 0.8 < scale < 1.25, scale
    assert abs(rms) < 0.08
    # the 66° guess was self-calibrated to the true 60° lens
    f_true = (W / 2) / math.tan(math.radians(TRUE_HFOV) / 2)
    assert abs(d["focal_px"] / f_true - 1) < 0.03, d["focal_px"]
    # progress was reported throughout and stayed within 0..1
    assert len(calls) > 10 and min(calls) >= 0.0 and max(calls) <= 1.0


def test_walk_is_densified_with_stereo_and_keyframes_stay_unposed(walk, walk_rec):
    kfs, _ = walk
    rec, _ = walk_rec
    assert rec.diagnostics["method_detail"] == "sfm_cpu + stereo", rec.diagnostics
    assert rec.dense
    samples = sum(int(np.count_nonzero(v.valid)) for v in rec.views if v.valid is not None)
    assert samples >= 20_000
    ok, why = select.assess(rec)
    assert ok, why
    # the SfM poses live in the views; the caller's keyframes (which COLMAP/MapAnything read as AR poses) don't
    assert all(kf.T_wc is None for kf in kfs)
    assert all(v.kf.T_wc is None for v in rec.views)
    names = {item["name"] for item in rec.lab}
    assert {"matches", "match_graph", "sparse_top", "sfm"} <= names
    for item in rec.lab:
        if item["kind"] == "image":
            assert item["bgr"].dtype == np.uint8 and item["bgr"].ndim == 3


@pytest.fixture(scope="module")
def photos(tmp_path_factory) -> tuple[list[Keyframe], dict[int, np.ndarray]]:
    out = tmp_path_factory.mktemp("photos")
    gt = synthetic.render_photo_set(out, n=16, w=W, h=H, seed=3, portrait_every=5)
    import cv2

    kfs, truth = [], {}
    for k, name in enumerate(gt["names"]):
        img = cv2.imread(str(out / name))
        h, w = img.shape[:2]
        f = gt["f35"] * math.hypot(w, h) / 43.27       # what an EXIF reader derives from FocalLengthIn35mmFilm
        K = np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1.0]])
        kfs.append(Keyframe(idx=k, t=0.0, path=out / name, size=(w, h), K=K, T_wc=None, sharpness=100.0))
        truth[k] = np.array(gt["poses"][k])
    return kfs, truth


def test_unordered_photo_set_with_portraits(photos, tmp_path):
    kfs, truth = photos
    assert len({kf.size for kf in kfs}) == 2  # landscape and portrait photos
    rec = reconstruct_sfm_cpu(kfs, {}, tmp_path, ordered=False, densify=False)
    d = rec.diagnostics
    assert d["registered"] >= 14, d
    assert d["focal_refined"] is False      # EXIF focal lengths are trusted
    assert d["camera_groups"] == 2
    rms, rel, _ = _ate(rec, truth)
    assert rel < 0.02, (rms, rel)
    assert len(rec.sparse_points) >= 1500
    ok, why = select.assess(rec)
    assert ok, why


def test_camera_height_hint_sets_metric_prior(photos, tmp_path):
    kfs, truth = photos
    rec = reconstruct_sfm_cpu(kfs[:12], {}, tmp_path, ordered=False, densify=False, camera_height_m=1.45)
    assert rec.metric is True and rec.scale_source == "prior"
    assert rec.diagnostics["prescale"]["source"] in ("camera_height_hint", "scene_depth_prior")
    _, _, scale = _ate(rec, truth)
    assert 0.85 < scale < 1.15, scale       # photos were taken at ~1.45 m


def test_stereo_handles_unequal_image_sizes(tmp_path):
    import cv2

    scene = synthetic.default_scene()
    eye = np.array([2.0, 1.2, 1.4])
    T1 = synthetic.look_at(eye, np.array([3.6, 4.5, 0.9]))
    T2 = T1.copy()
    T2[:3, 3] = eye + 0.25 * T1[:3, 0]                  # 25 cm sideways
    roll = np.eye(4)
    roll[:3, :3] = np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1.0]])  # phone turned to portrait

    def kf(i: int, T: np.ndarray, w: int, h: int, hfov: float) -> tuple[Keyframe, np.ndarray]:
        f = (w / 2) / math.tan(math.radians(hfov) / 2)
        K = np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1.0]])
        img, depth = synthetic.render(scene, K, T, w, h)
        _write(tmp_path / f"s{i}.jpg", img)
        return Keyframe(idx=i, t=0.0, path=tmp_path / f"s{i}.jpg", size=(w, h), K=K, T_wc=T, sharpness=1.0), depth

    ref, gt_depth = kf(0, T1, 480, 360, 66.0)
    f_ref = ref.K[0, 0]
    partners = [kf(1, T2, 720, 540, 66.0)[0],                                   # larger, same lens
                kf(2, T2 @ roll, 360, 480, 2 * math.degrees(math.atan(180 / f_ref)))[0]]  # portrait, same focal
    for other in partners:
        depth, K, color = stereo_depth(ref, other, None)
        assert depth.shape == color.shape[:2] == (480, 640)
        gt = cv2.resize(gt_depth, (640, 480), interpolation=cv2.INTER_NEAREST)
        ok = np.isfinite(depth)
        assert ok.mean() > 0.2, (other.size, ok.mean())
        rel = np.abs(depth[ok] - gt[ok]) / gt[ok]
        assert np.median(rel) < 0.03, (other.size, float(np.median(rel)))


def _caps(**over) -> dict:
    base = {"mapanything": False, "colmap": False, "mono_depth": True}
    base.update(over)
    return base


def _bundle(poses: bool, depth: bool, kind: str = "video_upload"):
    return SimpleNamespace(has_poses=poses, has_depth=depth, manifest={}, kind=kind, photos=[])


def test_plan_methods_order(monkeypatch):
    monkeypatch.setattr(select, "capabilities", lambda: _caps())
    assert select.plan_methods(_bundle(True, True), n_keyframes=80) == ["lidar", "stereo", "mono"]
    assert select.plan_methods(_bundle(True, False), n_keyframes=80) == ["stereo", "mono"]
    assert select.plan_methods(_bundle(False, False), n_keyframes=80) == ["sfm_cpu", "mono"]
    assert select.plan_methods(_bundle(False, False, "photo_set"), n_keyframes=2) == ["mono"]
    assert select.plan_methods(_bundle(False, False), n_keyframes=3) == ["sfm_cpu", "mono"]
    monkeypatch.setattr(select, "capabilities", lambda: _caps(mapanything=True, colmap=True))
    assert select.plan_methods(_bundle(False, False), n_keyframes=40) == ["mapanything", "colmap", "sfm_cpu", "mono"]
    assert select.plan_methods(_bundle(True, True), n_keyframes=40)[:4] == ["mapanything", "lidar", "stereo", "colmap"]
    monkeypatch.setattr(select, "capabilities", lambda: _caps(mono_depth=False))
    assert select.plan_methods(_bundle(False, False, "photo_set"), n_keyframes=1) == []
    assert select.plan_methods(_bundle(False, False), force="mono", n_keyframes=40) == ["mono", "sfm_cpu"]


def test_unknown_method_is_an_error_not_colmap(monkeypatch, tmp_path):
    monkeypatch.setattr(select, "capabilities", lambda: _caps(mono_depth=False))
    with pytest.raises(PipelineError) as e:
        select.reconstruct([], _bundle(False, False), {}, tmp_path, force="bogus")
    assert "unknown reconstruction method" in e.value.message


def test_job_cancelled_propagates_through_reconstruct(monkeypatch, tmp_path):
    monkeypatch.setattr(select, "capabilities", lambda: _caps())

    def cancelled(*a, **k):
        raise JobCancelled()

    monkeypatch.setattr(select, "_run", cancelled)
    with pytest.raises(JobCancelled):
        select.reconstruct([None] * 5, _bundle(False, False), {}, tmp_path)


def test_job_cancelled_propagates_out_of_sfm(photos, tmp_path):
    kfs, _ = photos
    seen = []

    def progress(p, msg=None):
        seen.append(p)
        if len(seen) > 3:      # cancel once matching is under way
            raise JobCancelled()

    with pytest.raises(JobCancelled):
        reconstruct_sfm_cpu(kfs, {}, tmp_path, progress, ordered=False)


def test_sfm_needs_three_images(tmp_path, photos):
    kfs, _ = photos
    with pytest.raises(PipelineError):
        reconstruct_sfm_cpu(kfs[:2], {}, tmp_path, ordered=False)
