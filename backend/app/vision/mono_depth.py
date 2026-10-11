"""CPU monocular metric depth: Depth Anything V2 metric-indoor Small (ONNX, Apache-2.0) through onnxruntime.

Model: ``depth_anything_v2_vits_indoor_dynamic.onnx`` (fabio-sim/Depth-Anything-ONNX v2.0.0, weights from
depth-anything/Depth-Anything-V2-Metric-Hypersim-Small). Dynamic input ``image [B,3,H,W]`` (H, W multiples of 14),
output ``depth [B,H,W]`` in metres: the graph ends in ``sigmoid × 20``, so values lie in (0, 20).
The file comes from ``SDT_DEPTH_ONNX`` or is discovered in ``<data_dir>/models``.

Pre-processing follows the official Depth Anything V2 code: RGB / 255, resize keeping the aspect ratio so the
short side becomes 518 and both sides are multiples of 14 (bicubic), ImageNet mean/std; the prediction is resized
back to the input size (bilinear).

The network predicts depth only, no intrinsics; callers that need a point cloud pair it with known intrinsics or
an assumed field of view (:func:`default_intrinsics`). It was trained on synthetic indoor scenes, so expect
10–30 % scale error on real photos: results built on it are single-view *estimates*.
"""
from __future__ import annotations

import logging
import math
import os
import threading
from functools import lru_cache
from pathlib import Path

import numpy as np

from ..config import get_settings

log = logging.getLogger("sdt.vision")

CHECKPOINT = "depth-anything-v2-small-metric-indoor"   # id in pipeline/licenses.py
KNOWN_FILES = ("depth_anything_v2_vits_indoor_dynamic.onnx", "depth_anything_v2_metric_indoor_small.onnx")
INPUT_SHORT_SIDE = 518
PATCH = 14
MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)
MAX_DEPTH_M = 20.0
DEFAULT_HFOV_DEG = 60.0

_load_lock = threading.Lock()


def find_model() -> Path | None:
    """The ONNX file to use, without loading it."""
    s = get_settings()
    if s.depth_onnx:
        p = Path(s.depth_onnx).expanduser()
        if p.is_file():
            return p
        log.warning("SDT_DEPTH_ONNX=%s does not exist; looking in %s", p, s.data_dir / "models")
    for name in KNOWN_FILES:
        p = s.data_dir / "models" / name
        if p.is_file():
            return p
    return None


def default_intrinsics(w: int, h: int, hfov_deg: float = DEFAULT_HFOV_DEG) -> np.ndarray:
    """Pinhole intrinsics for an assumed horizontal field of view (principal point at the centre)."""
    f = (w / 2) / math.tan(math.radians(hfov_deg) / 2)
    return np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1.0]])


def input_size(w: int, h: int) -> tuple[int, int]:
    """(width, height) fed to the network: aspect kept, short side ≥ 518, both multiples of 14 (official)."""
    scale = max(INPUT_SHORT_SIDE / h, INPUT_SHORT_SIDE / w)

    def snap(x: float) -> int:
        y = int(round(x / PATCH) * PATCH)
        return y if y >= INPUT_SHORT_SIDE else int(math.ceil(x / PATCH) * PATCH)

    return snap(w * scale), snap(h * scale)


class MonoDepth:
    """Thread-safe wrapper around one onnxruntime session (``InferenceSession.run`` may be called concurrently)."""

    name = CHECKPOINT

    def __init__(self, path: Path, threads: int | None = None) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads or max(1, min(4, (os.cpu_count() or 2) // 2))
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.path = path
        self.session = ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name

    def __repr__(self) -> str:
        return f"MonoDepth({self.path.name})"

    def predict(self, bgr: np.ndarray) -> np.ndarray:
        """Metric z-depth in metres (HxW float32, same size as the input image)."""
        import cv2

        if bgr.ndim == 2:
            bgr = cv2.cvtColor(bgr, cv2.COLOR_GRAY2BGR)
        elif bgr.shape[2] == 4:
            bgr = cv2.cvtColor(bgr, cv2.COLOR_BGRA2BGR)
        h, w = bgr.shape[:2]
        iw, ih = input_size(w, h)
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        x = (cv2.resize(rgb, (iw, ih), interpolation=cv2.INTER_CUBIC) - MEAN) / STD
        x = np.ascontiguousarray(x.transpose(2, 0, 1)[None], dtype=np.float32)
        depth = self.session.run(None, {self.input_name: x})[0][0]
        depth = cv2.resize(depth.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
        return np.clip(depth, 1e-3, MAX_DEPTH_M).astype(np.float32)

    def predict_with_intrinsics(self, bgr: np.ndarray, K: np.ndarray | None = None,
                                hfov_deg: float = DEFAULT_HFOV_DEG) -> tuple[np.ndarray, np.ndarray]:
        """``(depth_m, K)``: the CPU fallback for ``live.calibration.monocular_depth``. K is the given matrix or
        a pinhole with ``hfov_deg`` (the model itself does not estimate intrinsics)."""
        h, w = bgr.shape[:2]
        K = np.asarray(K, np.float64) if K is not None else default_intrinsics(w, h, hfov_deg)
        return self.predict(bgr), K


@lru_cache(maxsize=2)
def _load(path: str, mtime_ns: int) -> MonoDepth | None:
    from ..pipeline.licenses import LicenseError, assert_commercial

    try:
        assert_commercial(CHECKPOINT)
    except LicenseError as e:
        log.error("mono depth model refused: %s", e)
        return None
    try:
        md = MonoDepth(Path(path))
    except Exception as e:  # noqa: BLE001 - missing onnxruntime, corrupt file, blocked DLL
        log.warning("mono depth model unavailable (%s): %s", path, e)
        return None
    log.info("mono depth ready: %r", md)
    return md


def get_mono_depth() -> MonoDepth | None:
    """The shared model, or None when onnxruntime or the ONNX file is missing. A model installed later is
    picked up on the next call (cached per file and modification time)."""
    p = find_model()
    if p is None:
        return None
    try:
        mtime = p.stat().st_mtime_ns
    except OSError:
        return None
    with _load_lock:
        return _load(str(p), mtime)


get_mono_depth.cache_clear = _load.cache_clear  # type: ignore[attr-defined]
