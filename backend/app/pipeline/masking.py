"""People masking (so people do not become ghost geometry) and face blurring of stored frames (DT-FR-05).

Backends, best first:
* RF-DETR-Seg (Apache 2.0, GPU/torch) — person instance masks plus furniture detections;
* ``BoxSegmenter`` — the CPU YOLOX person detector (``app.vision.person_detector``, Apache 2.0) as dilated box masks;
* YuNet (ONNX, MIT) for faces, run through OpenCV.

When no person detector is installed the scan is flagged: photoreal training and sending crops to Gemini are
disabled, and with ``SDT_REQUIRE_PEOPLE_MASKING=true`` the scan fails instead. Model files are found through the
settings or, when unset, in ``data_dir/models/`` (where ``scripts/download_models.py`` and the Engine room put them).
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from ..config import get_settings

log = logging.getLogger("sdt.masking")

YUNET_FILE = "face_detection_yunet_2023mar.onnx"
HEAD_FRACTION = 0.30  # top part of a person box that is blurred when only boxes are known

# COCO classes from the instance segmenter that are furniture/fixtures we care about (mapped to categories)
COCO_FURNITURE = {
    "chair": "chair", "couch": "sofa", "bench": "bench", "dining table": "table", "potted plant": "plant",
    "refrigerator": "fridge", "tv": "screen", "oven": "machine", "microwave": "machine", "sink": "counter",
    "bed": "other", "toilet": "other", "book": None, "laptop": None, "bottle": None, "cup": None,
}

Box = tuple[float, float, float, float]  # x1, y1, x2, y2 in image pixels


@dataclass
class Detection:
    category: str
    label: str
    score: float
    box: Box
    mask: np.ndarray | None = None  # bool HxW


@dataclass
class FrameDetections:
    person_mask: np.ndarray
    people: int
    objects: list[Detection] = field(default_factory=list)
    boxes: list[Box] = field(default_factory=list)  # one box per detected person


class Segmenter:
    """RF-DETR-Seg wrapper. ``available`` is False when the package/weights cannot be loaded."""

    name = "rf-detr-seg"

    def __init__(self) -> None:
        self.model = None
        self.names: dict[int, str] = {}
        self.available = False
        try:  # pragma: no cover - requires torch + rfdetr
            from rfdetr import RFDETRSegPreview

            try:
                from rfdetr.util.coco_classes import COCO_CLASSES

                self.names = {int(k): str(v) for k, v in COCO_CLASSES.items()}
            except ImportError:
                self.names = {}
            self.model = RFDETRSegPreview()
            self.available = True
        except Exception as e:  # ImportError, weight download failure, CUDA issues…
            log.info("RF-DETR-Seg unavailable: %s", e)

    def __call__(self, bgr: np.ndarray, threshold: float = 0.4) -> FrameDetections:
        h, w = bgr.shape[:2]
        empty = FrameDetections(np.zeros((h, w), bool), 0)
        if not self.available:
            return empty
        try:  # pragma: no cover - requires the model
            rgb = bgr[:, :, ::-1].copy()
            det = self.model.predict(rgb, threshold=threshold)
            masks = getattr(det, "mask", None)
            person = np.zeros((h, w), bool)
            people = 0
            objs = []
            boxes: list[Box] = []
            for k in range(len(det.xyxy)):
                name = self.names.get(int(det.class_id[k]), str(det.class_id[k]))
                m = masks[k].astype(bool) if masks is not None else None
                if m is not None and m.shape != (h, w):
                    import cv2

                    m = cv2.resize(m.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST).astype(bool)
                if name == "person":
                    people += 1
                    boxes.append(tuple(float(v) for v in det.xyxy[k]))  # type: ignore[arg-type]
                    if m is not None:
                        person |= m
                    else:
                        x1, y1, x2, y2 = (int(v) for v in det.xyxy[k])
                        person[max(y1, 0):y2, max(x1, 0):x2] = True
                elif COCO_FURNITURE.get(name):
                    objs.append(Detection(COCO_FURNITURE[name], name, float(det.confidence[k]),
                                          tuple(float(v) for v in det.xyxy[k]), m))
            if person.any():
                import cv2

                person = cv2.dilate(person.astype(np.uint8), np.ones((15, 15), np.uint8)).astype(bool)
            return FrameDetections(person, people, objs, boxes)
        except Exception as e:
            log.warning("segmentation failed: %s", e)
            return empty


def _person_detector():
    """The shared CPU person detector (YOLOX through cv2.dnn), or None when it or its model is missing."""
    try:
        from ..vision.person_detector import get_person_detector
    except ImportError:
        return None
    try:
        return get_person_detector()
    except Exception as e:  # broken model file, licence refusal…
        log.warning("person detector unavailable: %s", e)
        return None


class BoxSegmenter:
    """CPU fallback when RF-DETR is not installed: person boxes from the YOLOX ONNX detector, dilated into masks.

    Boxes cover more than the person, which is what masking needs (no ghost geometry, nothing identifiable left).
    It finds no furniture, so object detection then relies on the geometry alone.
    """

    def __init__(self, detector: Any = None) -> None:
        self.detector = detector if detector is not None else _person_detector()

    @property
    def available(self) -> bool:
        return self.detector is not None

    @property
    def name(self) -> str | None:
        return getattr(self.detector, "name", "person-detector") if self.detector is not None else None

    def __call__(self, bgr: np.ndarray, threshold: float = 0.35) -> FrameDetections:
        h, w = bgr.shape[:2]
        mask = np.zeros((h, w), bool)
        if self.detector is None:
            return FrameDetections(mask, 0)
        try:
            found = self.detector.detect(bgr, conf=threshold)
        except Exception as e:
            log.warning("person detection failed: %s", e)
            return FrameDetections(mask, 0)
        boxes: list[Box] = []
        for b in found:
            x1, y1, x2, y2 = (float(v) for v in (b.x1, b.y1, b.x2, b.y2))
            x1, y1, x2, y2 = max(x1, 0.0), max(y1, 0.0), min(x2, float(w)), min(y2, float(h))
            if x2 <= x1 or y2 <= y1:
                continue
            boxes.append((x1, y1, x2, y2))
            mx, my = 0.08 * (x2 - x1) + 6, 0.05 * (y2 - y1) + 6  # dilate: arms, hair, shadows at the box edge
            mask[max(int(y1 - my), 0):min(int(y2 + my) + 1, h), max(int(x1 - mx), 0):min(int(x2 + mx) + 1, w)] = True
        return FrameDetections(mask, len(boxes), [], boxes)


def face_model_path() -> Path | None:
    """YuNet model: ``SDT_FACE_DETECTOR_ONNX`` when set, else ``data_dir/models/face_detection_yunet_2023mar.onnx``."""
    s = get_settings()
    if s.face_detector_onnx:
        return s.face_detector_onnx if s.face_detector_onnx.exists() else None
    p = s.data_dir / "models" / YUNET_FILE
    return p if p.exists() else None


class FaceBlurrer:
    def __init__(self, path: Path | None = None) -> None:
        import cv2

        self.det = None
        self._lock = threading.Lock()  # FaceDetectorYN keeps per-call state (input size); live previews share it
        path = path if path is not None else face_model_path()
        if path is not None and hasattr(cv2, "FaceDetectorYN"):
            try:
                from .licenses import assert_commercial

                assert_commercial("yunet-2023mar")
                self.det = cv2.FaceDetectorYN.create(str(path), "", (320, 320), 0.6, 0.3, 5000)
            except Exception as e:  # pragma: no cover
                log.warning("YuNet face detector unavailable: %s", e)

    @property
    def available(self) -> bool:
        return self.det is not None

    def faces(self, bgr: np.ndarray) -> list[tuple[int, int, int, int]]:
        if self.det is None:
            return []
        h, w = bgr.shape[:2]
        with self._lock:
            self.det.setInputSize((w, h))
            _, faces = self.det.detect(bgr)
        if faces is None:
            return []
        return [(int(f[0]), int(f[1]), int(f[2]), int(f[3])) for f in faces]

    def blur(self, bgr: np.ndarray, person_mask: np.ndarray | None = None,
             boxes: list[Box] | None = None) -> tuple[np.ndarray, bool]:
        """Blur faces (YuNet) and, as a safety net, the head region of every person: the top 30 % of each person
        box when boxes are known, else the top of every connected component of the person mask."""
        import cv2

        out = bgr.copy()
        regions = self.faces(bgr)
        if boxes:
            for x1, y1, x2, y2 in boxes:
                bw, bh = x2 - x1, y2 - y1
                if bw >= 2 and bh >= 2:
                    regions.append((int(x1), int(y1), int(bw), max(int(bh * HEAD_FRACTION), 8)))
        elif person_mask is not None and person_mask.any():
            n, _, stats, _ = cv2.connectedComponentsWithStats(person_mask.astype(np.uint8))
            for k in range(1, n):
                x, y, w, h, area = stats[k]
                if area > 400:
                    regions.append((x, y, w, max(int(h * 0.28), 8)))
        for x, y, w, h in regions:
            x0, y0 = max(x - w // 4, 0), max(y - h // 4, 0)
            x1, y1 = min(x + w + w // 4, out.shape[1]), min(y + h + h // 4, out.shape[0])
            if x1 > x0 and y1 > y0:
                roi = out[y0:y1, x0:x1]
                k = max(15, (max(roi.shape[:2]) // 3) | 1)
                out[y0:y1, x0:x1] = cv2.GaussianBlur(roi, (k, k), 0)
        return out, self.available or (person_mask is not None) or bool(boxes)


@lru_cache
def _rfdetr_segmenter() -> Segmenter:
    return Segmenter()


def get_segmenter() -> Segmenter | BoxSegmenter:
    """RF-DETR-Seg when installed, else the CPU box segmenter, else an unavailable segmenter (empty masks).
    A person-detector model installed while the server runs (Engine room) is used from the next call on."""
    seg = _rfdetr_segmenter()
    if seg.available:
        return seg
    box = BoxSegmenter()  # cheap: the detector itself is cached per model file
    return box if box.available else seg


get_segmenter.cache_clear = _rfdetr_segmenter.cache_clear  # type: ignore[attr-defined]


@lru_cache(maxsize=4)
def _face_blurrer(path: str | None, mtime_ns: int) -> FaceBlurrer:
    return FaceBlurrer(Path(path) if path else None)


def get_blurrer() -> FaceBlurrer:
    """The YuNet face blurrer, cached per model file: a model installed later is picked up on the next call."""
    p = face_model_path()
    try:
        mtime = p.stat().st_mtime_ns if p is not None else 0
    except OSError:
        p, mtime = None, 0
    return _face_blurrer(str(p) if p is not None else None, mtime)


get_blurrer.cache_clear = _face_blurrer.cache_clear  # type: ignore[attr-defined]


def masking_status() -> dict[str, Any]:
    seg = get_segmenter()
    return {"segmenter": seg.available, "person_detector": seg.name if seg.available else None,
            "face_blur": get_blurrer().available}
