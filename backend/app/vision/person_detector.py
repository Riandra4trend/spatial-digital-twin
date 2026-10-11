"""CPU person detector: YOLOX (ONNX) through OpenCV's DNN module, so no extra runtime dependency.

Models (both Apache-2.0, ids as in ``pipeline/licenses.py``):

* ``object_detection_yolox_2022nov.onnx``: YOLOX-S from opencv_zoo, input 640 (``yolox-s``, preferred);
* ``yolox_tiny.onnx``: the official YOLOX-Tiny release, input 416 (``yolox-tiny``, faster, less accurate).

The file comes from ``SDT_PERSON_DETECTOR_ONNX`` or is discovered in ``<data_dir>/models``. The int8 zoo exports are
never used: OpenCV 5's new DNN engine runs them but returns zero objectness everywhere.

Decoding follows the official export, which has no box decoding in the graph: raw BGR input (no normalisation),
letterboxed into the top-left corner with padding 114, anchors on strides 8/16/32 (x fastest),
``xy = (xy + grid) * stride``, ``wh = exp(wh) * stride``, score = objectness x P(person), then NMS at IoU 0.45.

The engine is chosen explicitly: ``ENGINE_NEW`` if a forward pass on a grey dummy works, else ``ENGINE_CLASSIC``.
A network is never used by two threads at once; a small pool (2 networks by default) lets two callers run in parallel.
"""
from __future__ import annotations

import logging
import queue
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from ..config import get_settings

log = logging.getLogger("sdt.vision")

STRIDES = (8, 16, 32)
PAD_VALUE = 114.0
NMS_IOU = 0.45
PERSON_CLASS = 0  # COCO "person"

# file name -> (licence-register id, network input size); discovery prefers the first match
KNOWN_MODELS: tuple[tuple[str, str, int], ...] = (
    ("object_detection_yolox_2022nov.onnx", "yolox-s", 640),
    ("yolox_s.onnx", "yolox-s", 640),
    ("yolox_tiny.onnx", "yolox-tiny", 416),
)
# Apache-2.0 checkpoints named in the spec: tolerated while the licence register does not list them yet
_KNOWN_APACHE = frozenset({"yolox-s", "yolox-tiny"})


@dataclass(frozen=True)
class PersonBox:
    """A detected person in source-image pixels."""

    x1: float
    y1: float
    x2: float
    y2: float
    score: float

    @property
    def foot(self) -> tuple[float, float]:
        """Bottom centre of the box: where the person stands."""
        return (self.x1 + self.x2) / 2.0, self.y2

    @property
    def width(self) -> float:
        return self.x2 - self.x1

    @property
    def height(self) -> float:
        return self.y2 - self.y1

    def as_list(self) -> list[float]:
        return [self.x1, self.y1, self.x2, self.y2]


@dataclass(frozen=True)
class ModelSpec:
    path: Path
    name: str
    input_size: int  # 0 = unknown, probed when loading


# ------------------------------------------------------------------------------------------- pure functions
@lru_cache(maxsize=4)
def anchor_grid(size: int) -> tuple[np.ndarray, np.ndarray]:
    """Grid offsets (N×2, x then y) and strides (N×1) of a square YOLOX input: stride 8, 16, 32, row-major, x fastest."""
    grids, strides = [], []
    for s in STRIDES:
        n = size // s
        xv, yv = np.meshgrid(np.arange(n), np.arange(n))  # official: meshgrid(arange(wsize), arange(hsize))
        grids.append(np.stack((xv, yv), 2).reshape(-1, 2))
        strides.append(np.full((n * n, 1), s))
    g = np.concatenate(grids).astype(np.float32)
    st = np.concatenate(strides).astype(np.float32)
    g.flags.writeable = False
    st.flags.writeable = False
    return g, st


def expected_anchors(size: int) -> int:
    return sum((size // s) ** 2 for s in STRIDES)


def as_bgr(img: np.ndarray) -> np.ndarray:
    """3-channel uint8 BGR view of a grey, BGR or BGRA image."""
    import cv2

    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    elif img.shape[2] == 4:
        img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
    if img.dtype != np.uint8:
        img = np.clip(img, 0, 255).astype(np.uint8)
    return img


def letterbox(bgr: np.ndarray, size: int) -> tuple[np.ndarray, float]:
    """NCHW float32 blob (BGR 0-255, image in the top-left corner, padding 114) and the resize ratio."""
    import cv2

    h, w = bgr.shape[:2]
    r = min(size / h, size / w)
    nw, nh = max(1, int(w * r)), max(1, int(h * r))
    pad = np.full((size, size, 3), PAD_VALUE, np.float32)
    pad[:nh, :nw] = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
    return np.ascontiguousarray(pad.transpose(2, 0, 1)[None]), r


def decode(out: np.ndarray, size: int, ratio: float, frame_w: int, frame_h: int, conf: float = 0.45,
           nms: float = NMS_IOU, max_det: int = 200) -> list[PersonBox]:
    """Raw YOLOX output (``[1, N, 85]`` or ``[N, 85]``) to person boxes in source pixels, best first."""
    import cv2

    o = np.asarray(out, np.float32)
    o = o.reshape(-1, o.shape[-1])
    grids, strides = anchor_grid(size)
    if o.shape[0] != len(grids) or o.shape[1] < 5 + PERSON_CLASS + 1:
        raise ValueError(f"unexpected YOLOX output {tuple(o.shape)} for a {size}px input")
    score = o[:, 4] * o[:, 5 + PERSON_CLASS]
    keep = np.flatnonzero(score >= conf)
    if keep.size == 0:
        return []
    o, score = o[keep], score[keep]
    centre = (o[:, :2] + grids[keep]) * strides[keep]
    wh = np.exp(np.clip(o[:, 2:4], -12.0, 12.0)) * strides[keep]
    xy = (centre - wh / 2.0) / ratio
    wh = wh / ratio
    idx = cv2.dnn.NMSBoxes(np.c_[xy, wh].astype(np.float64).tolist(), score.astype(np.float64).tolist(),
                           float(conf), float(nms))
    idx = np.asarray(idx, dtype=np.int64).reshape(-1)
    idx = idx[np.argsort(-score[idx], kind="stable")]
    boxes: list[PersonBox] = []
    for i in idx:
        x1 = float(np.clip(xy[i, 0], 0, frame_w))
        y1 = float(np.clip(xy[i, 1], 0, frame_h))
        x2 = float(np.clip(xy[i, 0] + wh[i, 0], 0, frame_w))
        y2 = float(np.clip(xy[i, 1] + wh[i, 1], 0, frame_h))
        if x2 - x1 < 2 or y2 - y1 < 2:
            continue
        boxes.append(PersonBox(round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1), round(float(score[i]), 4)))
        if len(boxes) >= max_det:
            break
    return boxes


# ------------------------------------------------------------------------------------------- the detector
class PersonDetector:
    """YOLOX person detector. ``detect`` is thread-safe; at most ``max_nets`` networks are created."""

    def __init__(self, spec: ModelSpec, max_nets: int = 2) -> None:
        self.path = spec.path
        self.name = spec.name
        self.input_size = spec.input_size
        self.engine: str | None = None
        self._max_nets = max(1, max_nets)
        self._pool: queue.LifoQueue = queue.LifoQueue()
        self._created = 0
        self._lock = threading.Lock()
        net = self._load()  # raises when no engine can run the model
        self._created = 1
        self._pool.put(net)

    def __repr__(self) -> str:
        return f"PersonDetector({self.name}, {self.input_size}px, engine={self.engine}, {self.path.name})"

    @staticmethod
    def _forward(net, blob: np.ndarray) -> np.ndarray:
        net.setInput(blob)
        out = net.forward(net.getUnconnectedOutLayersNames())
        return np.asarray(out[0] if isinstance(out, (tuple, list)) else out)

    def _load(self):
        """Read the network with an explicit engine, verified by a forward pass on a grey dummy."""
        import cv2

        engines = [(label, getattr(cv2.dnn, attr)) for label, attr in (("new", "ENGINE_NEW"), ("classic", "ENGINE_CLASSIC"))
                   if hasattr(cv2.dnn, attr)]
        if self.engine is not None:  # further copies use the engine that already worked
            engines = [e for e in engines if e[0] == self.engine] or engines
        if not engines:  # OpenCV 4.x: a single engine
            engines = [("default", None)]
        sizes = [self.input_size] if self.input_size else [640, 416]
        errors = []
        for label, engine in engines:
            for size in sizes:
                try:
                    net = (cv2.dnn.readNetFromONNX(str(self.path), engine=engine) if engine is not None
                           else cv2.dnn.readNetFromONNX(str(self.path)))
                    out = self._forward(net, np.full((1, 3, size, size), PAD_VALUE, np.float32))
                    rows = out.reshape(-1, out.shape[-1])
                    if rows.shape[0] != expected_anchors(size) or rows.shape[1] < 6:
                        raise ValueError(f"output shape {tuple(out.shape)} does not match a {size}px YOLOX input")
                    if not np.isfinite(rows).all():
                        raise ValueError("non-finite output on a dummy frame")
                except Exception as e:  # cv2.error (unsupported graph), ValueError
                    errors.append(f"{label}/{size}: {e}")
                    continue
                self.engine, self.input_size = label, size
                return net
        raise RuntimeError(f"no OpenCV DNN engine can run {self.path.name}: " + "; ".join(errors)[:600])

    def _acquire(self):
        try:
            return self._pool.get_nowait()
        except queue.Empty:
            pass
        with self._lock:
            create = self._created < self._max_nets
            if create:
                self._created += 1
        if create:
            try:
                return self._load()
            except Exception:
                with self._lock:
                    self._created -= 1
                raise
        return self._pool.get()

    def detect(self, bgr: np.ndarray, conf: float = 0.45, max_det: int = 200) -> list[PersonBox]:
        """People in a BGR (or grey/BGRA) frame, best first, in source pixels."""
        if bgr is None or bgr.size == 0:
            return []
        img = as_bgr(bgr)
        h, w = img.shape[:2]
        blob, ratio = letterbox(img, self.input_size)
        net = self._acquire()
        try:
            out = self._forward(net, blob)
        finally:
            self._pool.put(net)
        return decode(out, self.input_size, ratio, w, h, conf=conf, max_det=max_det)


# ------------------------------------------------------------------------------------------- discovery
_warned: set[str] = set()
_load_lock = threading.Lock()


def _warn_once(key: str, msg: str, *args) -> None:
    if key not in _warned:
        _warned.add(key)
        log.warning(msg, *args)


def _spec_for(path: Path) -> ModelSpec:
    for fname, name, size in KNOWN_MODELS:
        if path.name.lower() == fname:
            return ModelSpec(path, name, size)
    low = path.name.lower()
    if "tiny" in low:
        return ModelSpec(path, "yolox-tiny", 416)
    if "yolox_s" in low or "yolox-s" in low:
        return ModelSpec(path, "yolox-s", 640)
    return ModelSpec(path, path.stem, 0)  # unknown export: must be in the licence register; size is probed


def find_model() -> ModelSpec | None:
    """The person-detector checkpoint to use, without loading it (cheap: a few ``stat`` calls)."""
    s = get_settings()
    if s.person_detector_onnx:
        p = Path(s.person_detector_onnx).expanduser()
        if "int8" in p.name.lower():
            _warn_once(f"int8:{p}", "SDT_PERSON_DETECTOR_ONNX=%s is an int8 export, which OpenCV 5 cannot run "
                       "correctly; looking for the fp32 model instead", p)
        elif p.is_file():
            return _spec_for(p)
        else:
            _warn_once(f"missing:{p}", "SDT_PERSON_DETECTOR_ONNX=%s does not exist; looking in %s", p,
                       s.data_dir / "models")
    models = s.data_dir / "models"
    for fname, name, size in KNOWN_MODELS:
        p = models / fname
        if p.is_file():
            return ModelSpec(p, name, size)
    return None


def _license_ok(name: str) -> bool:
    from ..pipeline.licenses import REGISTER, LicenseError, assert_commercial

    try:
        assert_commercial(name)
        return True
    except LicenseError as e:
        if name in _KNOWN_APACHE and name not in REGISTER:
            _warn_once(f"licence:{name}", "%s is not in the licence register yet; loading it (Apache-2.0)", name)
            return True
        log.error("person detector %s refused: %s", name, e)
        return False


@lru_cache(maxsize=4)
def _load_detector(path: str, mtime_ns: int, name: str, size: int) -> PersonDetector | None:
    if not _license_ok(name):
        return None
    try:
        det = PersonDetector(ModelSpec(Path(path), name, size))
    except Exception as e:
        log.warning("person detector unavailable (%s): %s", path, e)
        return None
    log.info("person detector ready: %r", det)
    return det


def get_person_detector() -> PersonDetector | None:
    """The shared detector, or None when no usable model is installed. Loaded once per model file (cached);
    a model installed later is picked up on the next call."""
    spec = find_model()
    if spec is None:
        return None
    try:
        mtime = spec.path.stat().st_mtime_ns
    except OSError:
        return None
    with _load_lock:
        return _load_detector(str(spec.path), mtime, spec.name, spec.input_size)


def detector_name() -> str | None:
    """Name of the model that ``get_person_detector`` would load, without loading it (for capability lists)."""
    spec = find_model()
    return spec.name if spec is not None else None


get_person_detector.cache_clear = _load_detector.cache_clear  # type: ignore[attr-defined]
