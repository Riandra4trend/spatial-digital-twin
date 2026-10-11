"""YOLOX person detector: decoding maths on synthetic output tensors, letterboxing, model discovery and the licence
gate. A real load + forward runs only when the model file is available (``SDT_TEST_YOLOX_ONNX`` or
``backend/data/models``); ``SDT_TEST_PEOPLE_VIDEO`` adds a check on real footage."""
from __future__ import annotations

import math
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from app.config import get_settings
from app.vision import person_detector as pd


def _row(size: int, stride: int, gx: int, gy: int) -> int:
    """Index of grid cell (gx, gy) at ``stride`` in a flattened YOLOX output."""
    offset = 0
    for s in pd.STRIDES:
        n = size // s
        if s == stride:
            return offset + gy * n + gx
        offset += n * n
    raise ValueError(stride)


def _empty(size: int = 640) -> np.ndarray:
    return np.zeros((1, pd.expected_anchors(size), 85), np.float32)


def test_anchor_grid_is_stride_major_with_x_fastest():
    g, s = pd.anchor_grid(640)
    assert g.shape == (8400, 2) and s.shape == (8400, 1)
    assert g[1].tolist() == [1, 0] and g[80].tolist() == [0, 1]
    assert s[6399, 0] == 8 and s[6400, 0] == 16 and s[8000, 0] == 32
    assert g[_row(640, 16, 3, 1)].tolist() == [3, 1]
    assert pd.expected_anchors(416) == 3549


def test_decode_maps_a_person_back_to_source_pixels_and_suppresses_duplicates():
    size = 640
    out = _empty(size)
    # 1280×720 frame → letterbox ratio 0.5. Person: centre (168, 150), 80×160 in letterbox pixels.
    i = _row(size, 16, 10, 9)
    out[0, i, :4] = [0.5, 0.375, math.log(5.0), math.log(10.0)]
    out[0, i, 4], out[0, i, 5] = 0.9, 0.95
    # the same person again at stride 8, weaker: removed by NMS (IoU 0.84)
    j = _row(size, 8, 21, 19)
    out[0, j, :4] = [0.5, 0.5, math.log(10.0), math.log(20.0)]
    out[0, j, 4], out[0, j, 5] = 0.8, 0.8
    # a confident car (class 2) and a person below the threshold
    k = _row(size, 32, 5, 5)
    out[0, k, 4], out[0, k, 5], out[0, k, 7] = 0.99, 0.05, 0.99
    m = _row(size, 32, 15, 2)
    out[0, m, 4], out[0, m, 5] = 0.5, 0.5
    boxes = pd.decode(out, size, ratio=0.5, frame_w=1280, frame_h=720, conf=0.45)
    assert len(boxes) == 1
    b = boxes[0]
    assert b.score == pytest.approx(0.855, abs=1e-3)
    assert [b.x1, b.y1, b.x2, b.y2] == pytest.approx([256, 140, 416, 460], abs=0.2)
    assert b.foot == pytest.approx((336, 460), abs=0.2)


def test_decode_clips_to_the_frame_and_caps_detections():
    size = 416
    out = _empty(size)
    for n, gx in enumerate(range(2, 12, 2)):  # five separate people along the top row at stride 32
        r = _row(size, 32, gx, 0)
        out[0, r, :4] = [0.0, 0.0, 0.0, math.log(3.0)]  # 32×96 px, centre on the grid corner → clipped at y=0
        out[0, r, 4], out[0, r, 5] = 0.95 - n * 0.05, 0.99
    boxes = pd.decode(out, size, ratio=1.0, frame_w=416, frame_h=300, conf=0.3, max_det=3)
    assert len(boxes) == 3
    assert [round(b.score, 3) for b in boxes] == sorted((round(b.score, 3) for b in boxes), reverse=True)
    assert all(b.y1 == 0.0 and 0 <= b.x1 < b.x2 <= 416 for b in boxes)


def test_decode_rejects_an_output_of_the_wrong_size():
    with pytest.raises(ValueError):
        pd.decode(np.zeros((1, 100, 85), np.float32), 640, 1.0, 640, 640)


def test_letterbox_keeps_bgr_and_pads_bottom_right_with_114():
    img = np.zeros((100, 200, 3), np.uint8)
    img[..., 0] = 255  # blue
    blob, r = pd.letterbox(img, 640)
    assert blob.shape == (1, 3, 640, 640) and blob.dtype == np.float32
    assert r == pytest.approx(3.2)
    assert blob[0, :, 10, 10].tolist() == [255.0, 0.0, 0.0]          # no channel swap, no normalisation
    assert blob[0, :, 319, 639].tolist() == [255.0, 0.0, 0.0]        # resized image ends at row 320
    assert blob[0, :, 321, 10].tolist() == [114.0, 114.0, 114.0]     # padding below


def test_discovery_prefers_yolox_s_and_never_uses_int8(monkeypatch, tmp_path):
    s = get_settings()
    monkeypatch.setattr(s, "data_dir", tmp_path)
    monkeypatch.setattr(s, "person_detector_onnx", None)
    assert pd.find_model() is None and pd.get_person_detector() is None and pd.detector_name() is None
    models = tmp_path / "models"
    models.mkdir()
    (models / "yolox_tiny.onnx").write_bytes(b"x")
    assert pd.find_model() == pd.ModelSpec(models / "yolox_tiny.onnx", "yolox-tiny", 416)
    (models / "object_detection_yolox_2022nov.onnx").write_bytes(b"x")
    assert pd.find_model().name == "yolox-s" and pd.find_model().input_size == 640
    int8 = tmp_path / "object_detection_yolox_2022nov_int8.onnx"
    int8.write_bytes(b"x")
    monkeypatch.setattr(s, "person_detector_onnx", int8)
    assert pd.find_model().path.name == "object_detection_yolox_2022nov.onnx"  # the int8 export is skipped
    # an unreadable model file is reported as "no detector", not as a crash
    monkeypatch.setattr(s, "person_detector_onnx", models / "object_detection_yolox_2022nov.onnx")
    assert pd.get_person_detector() is None


def test_licence_gate(monkeypatch):
    from app.pipeline import licenses

    monkeypatch.setattr(get_settings(), "allow_noncommercial_models", False)
    monkeypatch.delitem(licenses.REGISTER, "yolox-s", raising=False)
    assert pd._license_ok("yolox-s")                      # known Apache-2.0 export, register entry pending
    assert not pd._license_ok("some-custom-detector")     # unknown checkpoints stay refused
    monkeypatch.setitem(licenses.REGISTER, "yolox-tiny", {"license": "CC-BY-NC-4.0", "commercial": False})
    assert not pd._license_ok("yolox-tiny")               # a register entry always wins


def _model_path() -> Path | None:
    candidates = [os.environ.get("SDT_TEST_YOLOX_ONNX"),
                  Path(__file__).resolve().parents[1] / "data" / "models" / "object_detection_yolox_2022nov.onnx"]
    for c in candidates:
        if c and Path(c).is_file():
            return Path(c)
    return None


MODEL = _model_path()


@pytest.mark.skipif(MODEL is None, reason="YOLOX model not available (set SDT_TEST_YOLOX_ONNX)")
def test_real_model_loads_and_runs_from_several_threads():
    det = pd.PersonDetector(pd.ModelSpec(MODEL, "yolox-s", 640))
    assert det.engine in ("new", "classic", "default") and det.input_size == 640
    grey = np.full((480, 640, 3), 127, np.uint8)
    assert det.detect(grey) == []
    with ThreadPoolExecutor(3) as ex:
        assert list(ex.map(lambda _: det.detect(grey), range(4))) == [[]] * 4
    video = os.environ.get("SDT_TEST_PEOPLE_VIDEO")
    if video and Path(video).is_file():
        import cv2

        cap = cv2.VideoCapture(video)
        found = 0
        for i in range(400):
            ok, frame = cap.read()
            if not ok:
                break
            if i % 40 == 0:
                found = max(found, len([b for b in det.detect(frame) if b.score > 0.5]))
        cap.release()
        assert found >= 1
