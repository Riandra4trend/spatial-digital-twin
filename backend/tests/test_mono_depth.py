"""CPU monocular metric depth (Depth Anything V2 metric-indoor Small via onnxruntime) and the single-view
reconstruction built on it.

The 99 MB model is not part of the repository: the tests run when it is found at ``SDT_TEST_DEPTH_ONNX`` or in
``backend/data/models`` (where ``scripts/download_models.py`` puts it) and are skipped otherwise.
"""
from __future__ import annotations

import math
import os
from pathlib import Path

import numpy as np
import pytest

from app.config import get_settings
from app.pipeline import synthetic
from app.pipeline.frames import Keyframe

MODEL_NAME = "depth_anything_v2_vits_indoor_dynamic.onnx"


def _model_path() -> Path | None:
    candidates = [os.environ.get("SDT_TEST_DEPTH_ONNX"), Path(__file__).resolve().parents[1] / "data" / "models" / MODEL_NAME]
    for c in candidates:
        if c and Path(c).is_file():
            return Path(c)
    return None


pytest.importorskip("onnxruntime")
MODEL = _model_path()
pytestmark = pytest.mark.skipif(MODEL is None, reason="Depth Anything V2 metric-indoor ONNX not installed")


@pytest.fixture()
def mono(monkeypatch):
    from app.vision import mono_depth

    monkeypatch.setattr(get_settings(), "depth_onnx", MODEL)
    mono_depth.get_mono_depth.cache_clear()
    md = mono_depth.get_mono_depth()
    assert md is not None
    yield md
    mono_depth.get_mono_depth.cache_clear()


def _room_view(w: int = 480, h: int = 360) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    scene = synthetic.default_scene()
    f = (w / 2) / math.tan(math.radians(66) / 2)
    K = np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1.0]])
    T = synthetic.look_at(np.array([0.9, 0.8, 1.45]), np.array([4.5, 3.8, 0.8]))
    img, depth = synthetic.render(scene, K, T, w, h)
    return img, depth, K


def test_input_size_follows_the_official_resize():
    from app.vision.mono_depth import input_size

    assert input_size(640, 480) == (686, 518)
    assert input_size(480, 640) == (518, 686)
    w, h = input_size(4032, 3024)
    assert h == 518 and w % 14 == 0


def test_capability_flag_and_model_discovery(mono):
    from app.pipeline.capabilities import mono_depth_available

    assert mono_depth_available()
    assert mono.name == "depth-anything-v2-small-metric-indoor"


def test_predict_returns_metric_depth_aligned_with_the_scene(mono):
    img, gt, _ = _room_view()
    depth = mono.predict(img)
    assert depth.shape == img.shape[:2] and depth.dtype == np.float32
    assert np.all(np.isfinite(depth)) and depth.min() > 0 and depth.max() <= 20.0
    ok = gt < 8.0
    # metric indoor prior: the overall scale is right within a factor of two on a synthetic room …
    ratio = float(np.median(gt[ok] / depth[ok]))
    assert 0.5 < ratio < 2.0, ratio
    # … and near/far ordering follows the geometry
    a, b = gt[ok][::97], depth[ok][::97]
    rank = lambda x: np.argsort(np.argsort(x))  # noqa: E731
    rho = np.corrcoef(rank(a), rank(b))[0, 1]
    assert rho > 0.6, rho


def test_predict_with_intrinsics_contract(mono):
    img, _, K = _room_view(320, 240)
    depth, K60 = mono.predict_with_intrinsics(img)
    assert depth.shape == (240, 320)
    assert abs(math.degrees(2 * math.atan(160 / K60[0, 0])) - 60.0) < 1e-6   # assumed 60° HFOV
    _, K_given = mono.predict_with_intrinsics(img, K=K)
    assert np.allclose(K_given, K)


def test_single_view_reconstruction(mono, tmp_path):
    import cv2

    from app.pipeline.reconstruction.mono import reconstruct_mono
    from app.pipeline.reconstruction.select import assess

    img, _, K = _room_view()
    cv2.imwrite(str(tmp_path / "photo.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 95])
    kf = Keyframe(idx=0, t=0.0, path=tmp_path / "photo.jpg", size=(img.shape[1], img.shape[0]), K=K, T_wc=None,
                  sharpness=1.0)
    rec = reconstruct_mono([kf], {})
    assert rec.method == "mono" and rec.world == "arbitrary"
    assert rec.metric is True and rec.scale_source == "model"
    assert rec.diagnostics["method_detail"] == "mono-depth"
    assert rec.diagnostics["single_view"] is True and "single-view estimate" in rec.diagnostics["warning"]
    assert len(rec.views) == 1 and np.allclose(rec.views[0].T_wc, np.eye(4))
    assert rec.views[0].depth is not None and rec.views[0].valid.mean() > 0.5
    assert len(rec.sparse_points) >= 3000 and len(rec.sparse_colors) == len(rec.sparse_points)
    ok, why = assess(rec)
    assert ok, why
    depth_images = [i for i in rec.lab if i["kind"] == "image"]
    assert depth_images and depth_images[0]["people"] is False
