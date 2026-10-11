"""Server-side camera streams: CCTV/IP cameras, looped video files and browser devices become people on the twin.

* One supervisor thread (``sdt-streams``) reconciles the ``camera_streams`` rows every few seconds and on demand
  (``streams.reconcile(camera_id)`` after any camera change). All database reads happen there or in the request
  that changed the camera; frame loops never touch the database.
* Each URL or file camera gets a reader thread that keeps only the newest frame (draining network buffers). Video
  files play at their own frame rate and loop; tracker ids get a new prefix per loop/connection so a restarted video
  never teleports an old avatar.
* Frames are processed on a small shared pool (``sdt-detect``, 2 workers): YOLOX person detection, an IoU/distance
  tracker for stable per-camera ids, foot points projected through the calibration homography, a role from the
  plan's staff zones, then ``publish`` to the live hub with ``t`` stamped at publish time (the hub fuses only
  observations younger than 0.6 s).
* Browser devices (laptop webcam, phone) push JPEG frames over a WebSocket; ``PushSession`` runs them through the same
  pipeline.

Privacy (DT-FR-05): frames stay in memory. Only the newest annotated preview (heads and faces blurred) is kept for the
preview endpoints, which need ``camera:manage`` or a signed URL. Nothing image-derived goes through the hub, which
share-link viewers can read.
"""
from __future__ import annotations

import base64
import itertools
import logging
import math
import os
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

import numpy as np

from ..config import get_settings
from .ingest import CameraGeom, Item, floor_points, publish, to_calibration_px
from .tracker import TrackedBox, Tracker

log = logging.getLogger("sdt.streams")

STREAM_SOURCES = ("rtsp", "file", "browser")
EMPLOYEE_ZONE_KINDS = frozenset({"service", "kitchen", "staff", "back_of_house", "bar"})
DEFAULT_SETTINGS: dict[str, Any] = {"fps_target": 4.0, "conf_threshold": 0.45, "default_role": "customer",
                                    "privacy_blur": True, "loop": True, "max_people": 200, "roi": None}
OPEN_TIMEOUT_MS = 5000
TEST_TIMEOUT_MS = 6000
PREVIEW_MAX_FPS = 8.0
PREVIEW_IDLE_FPS = 1.0          # preview rate while nobody watches (the snapshot endpoint stays fresh)
PREVIEW_DEMAND_S = 30.0
PREVIEW_MAX_SIDE = 960
SUPERVISE_EVERY_S = 5.0
LAYOUT_TTL_S = 30.0
BACKOFF_MAX_S = 30.0
PLAN_MARGIN_M = 1.5             # floor points further outside the plan are projection errors (e.g. near the horizon)
NO_DETECTOR = "person detector model not installed"

# brand colours (BGR): avatar customer #FF7A45, staff #0E9A80, unknown #B9A79D, holo #6E54F5, camera #3BA7F5
COLOR_ROLE = {"customer": (69, 122, 255), "employee": (128, 154, 14), "unknown": (157, 167, 185)}
COLOR_TENTATIVE = (245, 84, 110)
COLOR_CAMERA = (245, 167, 59)
COLOR_INK = (14, 19, 31)

_FACE_LOCK = threading.Lock()   # the shared YuNet detector is not thread-safe


def iso(t: float | None) -> str | None:
    if t is None:
        return None
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# ------------------------------------------------------------------------------------------- settings & config
def effective_settings(raw: dict | None, source: str | None = None) -> dict[str, Any]:
    """Stored settings with defaults filled in and out-of-range values clamped (rows may come from scripts)."""
    out = dict(DEFAULT_SETTINGS)
    raw = raw if isinstance(raw, dict) else {}

    def number(key: str, lo: float, hi: float, cast: Callable = float) -> None:
        v = raw.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            out[key] = cast(min(max(v, lo), hi))

    number("fps_target", 1, 10)
    number("conf_threshold", 0.05, 0.95)
    number("max_people", 1, 500, int)
    if raw.get("default_role") in ("customer", "employee", "unknown"):
        out["default_role"] = raw["default_role"]
    for key in ("privacy_blur", "loop"):
        if isinstance(raw.get(key), bool):
            out[key] = raw[key]
    roi = raw.get("roi")
    try:
        if isinstance(roi, (list, tuple)) and 3 <= len(roi) <= 64:
            pts = [[float(p[0]), float(p[1])] for p in roi]
            out["roi"] = pts if all(math.isfinite(v) for p in pts for v in p) else None
    except (TypeError, ValueError, IndexError):
        out["roi"] = None
    if source not in (None, "file"):
        out.pop("loop")
    return out


def plan_extent(layout: Any, margin: float = 0.0) -> tuple[float, float, float, float] | None:
    """Bounding box (min x, min y, max x, max y) of the plan's walls, rooms, zones and objects."""
    xs: list[float] = []
    ys: list[float] = []
    for w in layout.walls:
        xs += [w.a[0], w.b[0]]
        ys += [w.a[1], w.b[1]]
    for coll in (layout.rooms, layout.zones):
        for el in coll:
            xs += [p[0] for p in el.polygon]
            ys += [p[1] for p in el.polygon]
    for o in layout.objects:
        xs.append(o.position[0])
        ys.append(o.position[1])
    if not xs:
        return None
    return min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin


@dataclass(frozen=True)
class SpaceZones:
    """What the stream needs from the published plan: staff zones (role) and the plan's extent."""

    staff: tuple[tuple[str, Any], ...]          # (level id, prepared shapely polygon)
    bounds: tuple[float, float, float, float] | None

    @classmethod
    def from_layout(cls, layout: Any) -> SpaceZones:
        import shapely

        from ..geometry.shapes import polygon_from_coords

        staff = []
        for z in layout.zones:
            if z.kind in EMPLOYEE_ZONE_KINDS:
                poly = polygon_from_coords(z.polygon)
                shapely.prepare(poly)
                staff.append((z.level, poly))
        return cls(tuple(staff), plan_extent(layout, PLAN_MARGIN_M))

    def inside(self, x: float, y: float) -> bool:
        b = self.bounds
        return b is None or (b[0] <= x <= b[2] and b[1] <= y <= b[3])

    def role(self, x: float, y: float, level: str, default: str) -> str:
        import shapely

        for lv, poly in self.staff:
            if lv == level and shapely.contains_xy(poly, x, y):
                return "employee"
        return default


@dataclass(frozen=True)
class CamConfig:
    """Immutable snapshot of a camera for the stream threads."""

    camera_id: str
    space_id: str
    name: str
    source: str
    url: str | None
    file_key: str | None
    enabled: bool
    settings: dict[str, Any]
    geom: CameraGeom
    zones: SpaceZones | None

    @property
    def source_key(self) -> tuple:
        return self.source, self.url, self.file_key


@dataclass(frozen=True)
class Preview:
    jpeg: bytes
    t: float
    seq: int
    width: int
    height: int


@dataclass
class FrameResult:
    seq: int
    t: float
    frame_size: tuple[int, int]
    people: int
    detect_ms: float | None
    calibrated: bool
    detections: list[dict[str, Any]]
    warning: str | None = None

    def message(self) -> dict[str, Any]:
        msg = {"type": "result", "seq": self.seq, "t": round(self.t, 3), "frame_size": list(self.frame_size),
               "people": self.people, "detect_ms": None if self.detect_ms is None else round(self.detect_ms),
               "calibrated": self.calibrated, "detections": self.detections}
        if self.warning:
            msg["warning"] = self.warning
        return msg


# ------------------------------------------------------------------------------------------- image helpers
def downscale(img: np.ndarray, max_side: int) -> tuple[np.ndarray, float]:
    import cv2

    h, w = img.shape[:2]
    k = min(1.0, max_side / max(h, w))
    if k >= 1.0:
        return img, 1.0
    return cv2.resize(img, (max(1, round(w * k)), max(1, round(h * k))), interpolation=cv2.INTER_AREA), k


def encode_jpeg(img: np.ndarray, quality: int = 80) -> bytes:
    import cv2

    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
    if not ok:
        raise ValueError("JPEG encoding failed")
    return buf.tobytes()


def _faces(img: np.ndarray) -> list[tuple[int, int, int, int]] | None:
    """YuNet face boxes, or None when no face model is installed."""
    try:
        from ..pipeline.masking import get_blurrer

        blurrer = get_blurrer()
        if not blurrer.available:
            return None
        with _FACE_LOCK:
            return [tuple(int(v) for v in f[:4]) for f in blurrer.faces(img)]  # type: ignore[misc]
    except Exception as e:  # a broken face model must not stop the stream
        log.debug("face detection failed: %s", e)
        return None


def blur_regions(img: np.ndarray, regions: list[tuple[float, float, float, float]]) -> None:
    """Blur (x, y, w, h) regions in place with a soft-edged oval, grown by 15 % on every side. The blur is strong
    enough (σ ≈ 15 % of the region) to remove facial detail."""
    import cv2

    H, W = img.shape[:2]
    for x, y, w, h in regions:
        x0, y0 = max(int(x - w * 0.15), 0), max(int(y - h * 0.15), 0)
        x1, y1 = min(int(x + w * 1.15) + 1, W), min(int(y + h * 1.15) + 1, H)
        rw, rh = x1 - x0, y1 - y0
        if rw < 2 or rh < 2:
            continue
        roi = img[y0:y1, x0:x1]
        blurred = cv2.GaussianBlur(roi, (0, 0), max(3.0, 0.15 * max(rw, rh)))
        mask = np.zeros((rh, rw), np.float32)
        cv2.ellipse(mask, (rw // 2, rh // 2), (max(rw // 2, 1), max(rh // 2, 1)), 0, 0, 360, 1.0, -1, cv2.LINE_AA)
        mask = cv2.GaussianBlur(mask, (0, 0), max(1.0, 0.06 * min(rw, rh)))[..., None]
        img[y0:y1, x0:x1] = (roi * (1.0 - mask) + blurred * mask).astype(np.uint8)


def head_regions(boxes: list[Any], k: float = 1.0) -> list[tuple[float, float, float, float]]:
    """Top 30 % of each person box (scaled by ``k``): where the head is."""
    return [(b.x1 * k, b.y1 * k, (b.x2 - b.x1) * k, max((b.y2 - b.y1) * 0.3 * k, 8.0)) for b in boxes]


def pixelate(img: np.ndarray, block: int = 16) -> np.ndarray:
    import cv2

    h, w = img.shape[:2]
    small = cv2.resize(img, (max(1, w // block), max(1, h // block)), interpolation=cv2.INTER_AREA)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST)


def anonymize(img: np.ndarray, boxes: list[Any] | None, k: float = 1.0) -> tuple[np.ndarray, str]:
    """Blur faces (YuNet) and the head of every person box. With neither a face nor a person model the whole image
    is pixelated, because nothing tells us where people are. Returns ``(image, method)``."""
    out = img.copy()
    faces = _faces(out)
    if faces is None and boxes is None:
        return pixelate(out), "pixelated"
    regions = list(faces or []) + head_regions(boxes or [], k)
    blur_regions(out, regions)
    method = "+".join(m for m, on in (("faces", faces is not None), ("people", boxes is not None)) if on)
    return out, method


def _label(img: np.ndarray, text: str, x: int, y: int, color: tuple[int, int, int]) -> None:
    import cv2

    font, scale, th = cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1
    (tw, tht), base = cv2.getTextSize(text, font, scale, th)
    y0 = max(y - tht - base - 4, 0)
    cv2.rectangle(img, (x, y0), (x + tw + 8, y0 + tht + base + 4), color, -1, cv2.LINE_AA)
    cv2.putText(img, text, (x + 4, y0 + tht + 2), font, scale, (255, 255, 255), th, cv2.LINE_AA)


def render_preview(frame: np.ndarray, tracked: list[TrackedBox], roles: list[str | None], *, blur: bool,
                   have_detector: bool, roi: list[list[float]] | None, roi_scale: tuple[float, float]) -> np.ndarray:
    """Annotated, privacy-safe preview: boxes and ids in the brand colours, heads/faces blurred."""
    import cv2

    img, k = downscale(frame, PREVIEW_MAX_SIDE)
    img = img.copy() if img is frame else img
    if blur:
        img, _ = anonymize(img, tracked if have_detector else None, k)
    if roi:
        pts = (np.asarray(roi, np.float64) / np.asarray(roi_scale) * k).astype(np.int32)
        cv2.polylines(img, [pts], True, COLOR_CAMERA, 1, cv2.LINE_AA)
    for tb, role in zip(tracked, roles):
        color = COLOR_ROLE.get(role or "unknown", COLOR_ROLE["unknown"]) if tb.confirmed else COLOR_TENTATIVE
        p1 = (int(tb.x1 * k), int(tb.y1 * k))
        p2 = (int(tb.x2 * k), int(tb.y2 * k))
        cv2.rectangle(img, p1, p2, color, 2, cv2.LINE_AA)
        foot = (int((tb.x1 + tb.x2) / 2 * k), int(tb.y2 * k))
        cv2.circle(img, foot, 4, color, -1, cv2.LINE_AA)
        cv2.circle(img, foot, 4, (255, 255, 255), 1, cv2.LINE_AA)
        _label(img, f"#{tb.id}" if tb.confirmed else "new", p1[0], p1[1], color)
    n = len(tracked)
    _label(img, f"{n} {'person' if n == 1 else 'people'}", 8, 26, COLOR_INK)
    return img


# ------------------------------------------------------------------------------------------- capture helpers
def _ffmpeg_options() -> None:
    # RTSP over TCP survives NAT and packet loss far better than UDP; respect an operator's own choice
    os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")


def open_capture(source: str, is_file: bool, timeout_ms: int = OPEN_TIMEOUT_MS):
    """``cv2.VideoCapture`` for a local file or a network URL (open/read timeouts; the default is a 30 s hang).
    Returns None when the source cannot be opened."""
    import cv2

    if is_file:
        cap = cv2.VideoCapture(source, cv2.CAP_FFMPEG)
    else:
        _ffmpeg_options()
        cap = cv2.VideoCapture(source, cv2.CAP_FFMPEG,
                               [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, int(timeout_ms), cv2.CAP_PROP_READ_TIMEOUT_MSEC,
                                int(timeout_ms)])
    if not cap.isOpened():
        cap.release()
        return None
    return cap


def sane_fps(v: float | None) -> float | None:
    return float(v) if v and 1.0 <= v <= 120.0 else None


def probe_video_file(path: str) -> dict[str, Any]:
    """fps, frame count, size and duration of a video file; raises ``ValueError`` when it cannot be decoded."""
    import cv2

    cap = open_capture(path, is_file=True)
    if cap is None:
        raise ValueError("the video could not be opened (supported: MP4, MOV, WebM, AVI, MKV with common codecs)")
    try:
        ok, frame = cap.read()
        if not ok or frame is None:
            raise ValueError("no decodable frames in the video")
        fps = sane_fps(cap.get(cv2.CAP_PROP_FPS))
        frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    finally:
        cap.release()
    h, w = frame.shape[:2]
    if min(w, h) < 120:
        raise ValueError(f"the video is only {w}×{h}; use at least 320×240")
    duration = frames / fps if frames > 0 and fps else None
    return {"width": w, "height": h, "fps": fps, "frames": frames if frames > 0 else None,
            "duration_s": round(duration, 2) if duration else None}


def test_source(source: str, is_file: bool, detector: Any = None) -> dict[str, Any]:
    """Open a camera URL or video file once, grab a frame and return a blurred ≤ 960 px JPEG data URL."""
    import cv2

    t0 = time.perf_counter()

    def ms() -> int:
        return int((time.perf_counter() - t0) * 1000)

    cap = open_capture(source, is_file, TEST_TIMEOUT_MS)
    if cap is None:
        return {"ok": False, "ms": ms(), "error": "could not open the video file" if is_file else
                "could not connect: check the URL, the user name/password and that this server can reach the camera"}
    try:
        frame = None
        for _ in range(1 if is_file else 3):  # a stream's first read can fail while the decoder waits for a keyframe
            ok, f = cap.read()
            if ok and f is not None:
                frame = f
                break
        fps = sane_fps(cap.get(cv2.CAP_PROP_FPS))
    finally:
        cap.release()
    if frame is None:
        return {"ok": False, "ms": ms(), "error": "connected, but no video frame arrived within 6 s"}
    h, w = frame.shape[:2]
    small, k = downscale(frame, PREVIEW_MAX_SIDE)
    boxes = None
    if detector is not None:
        try:
            boxes = detector.detect(frame, conf=0.3)
        except Exception as e:  # pragma: no cover - defensive
            log.warning("detection failed during a camera test: %s", e)
    img, _ = anonymize(small, boxes, k)
    data = base64.b64encode(encode_jpeg(img, 80)).decode()
    return {"ok": True, "width": w, "height": h, "fps": fps, "ms": ms(), "snapshot": f"data:image/jpeg;base64,{data}",
            "error": None}


def median_frame(frames: list[np.ndarray]) -> np.ndarray:
    """Per-pixel temporal median: removes people walking through a fixed camera's view."""
    sizes = {f.shape for f in frames}
    if len(sizes) > 1:  # resolution changed mid-capture: keep the most common size
        common = max(sizes, key=lambda s: sum(1 for f in frames if f.shape == s))
        frames = [f for f in frames if f.shape == common]
    return np.median(np.stack(frames), axis=0).astype(np.uint8)


def capture_frames(source: str, is_file: bool, n: int = 15, max_s: float = 8.0,
                   timeout_ms: int = TEST_TIMEOUT_MS, max_span_s: float = 120.0) -> list[np.ndarray]:
    """``n`` frames spread over time: a live stream is sampled for up to ``max_s`` seconds; a video file is sampled
    evenly over its first ``max_span_s`` seconds (no waiting). Raises ``ValueError`` when nothing can be read."""
    import cv2

    cap = open_capture(source, is_file, timeout_ms)
    if cap is None:
        raise ValueError("could not open the video file" if is_file else "could not connect to the camera")
    frames: list[np.ndarray] = []
    try:
        if is_file:
            fps = sane_fps(cap.get(cv2.CAP_PROP_FPS)) or 25.0
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            span = int(min(total if total > 0 else fps * max_span_s, fps * max_span_s))
            wanted = set(np.linspace(0, max(span - 1, 0), num=max(n, 1)).round().astype(int).tolist())
            for i in range(max(span, n)):
                if not cap.grab():
                    break
                if i in wanted:
                    ok, f = cap.retrieve()
                    if ok and f is not None:
                        frames.append(f)
                    if len(frames) >= len(wanted):
                        break
        else:
            deadline = time.monotonic() + max_s
            every = max_s / max(n, 1)
            last = -1e9
            while len(frames) < n and time.monotonic() < deadline:
                if not cap.grab():
                    break
                now = time.monotonic()
                if now - last >= every:
                    ok, f = cap.retrieve()
                    if ok and f is not None:
                        frames.append(f)
                        last = now
    finally:
        cap.release()
    if not frames:
        raise ValueError("no frames could be read from the camera")
    return frames


# ------------------------------------------------------------------------------------------- per-camera pipeline
class CameraPipeline:
    """Detection → tracking → projection → publish → preview for one camera, plus its live status.

    ``process`` is called by one thread at a time (a lock enforces it); status and preview reads are thread-safe.
    """

    def __init__(self, cfg: CamConfig) -> None:
        self.cfg = cfg
        self.camera_id = cfg.camera_id
        self.tracker = Tracker()
        self._process_lock = threading.Lock()
        self._lock = threading.Lock()
        self._busy = False
        self._reset_prefix: str | None = None
        self.state = "idle"
        self.last_error: str | None = None
        self.detector: str | None = None
        self.fps: float | None = None
        self.detect_ms: float | None = None
        self.latency_ms: float | None = None
        self.people = 0
        self.frame_size: tuple[int, int] | None = None
        self.last_frame_t: float | None = None
        self.source_fps: float | None = None
        self.device: str | None = None
        self.preview: Preview | None = None
        self.last_frame: tuple[int, np.ndarray] | None = None   # (seq, raw frame) for still capture; memory only
        self.preview_wanted_until = 0.0
        self.seq = 0
        self._last_done: float | None = None
        self._last_preview = 0.0

    # -- scheduling ------------------------------------------------------------------------------------------
    def try_begin(self) -> bool:
        with self._lock:
            if self._busy:
                return False
            self._busy = True
            return True

    def end(self) -> None:
        with self._lock:
            self._busy = False

    def request_reset(self, prefix: str) -> None:
        """New connection / video loop: forget tracks before the next frame (ids get ``prefix``)."""
        self._reset_prefix = prefix

    # -- status ----------------------------------------------------------------------------------------------
    def set_state(self, state: str, error: str | None | object = ..., *, clear: bool = False) -> None:
        with self._lock:
            self.state = state
            if error is not ...:
                self.last_error = error  # type: ignore[assignment]
            if clear:
                self.people, self.fps, self._last_done = 0, None, None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"state": self.state, "fps": None if self.fps is None else round(self.fps, 1),
                    "detect_ms": None if self.detect_ms is None else round(self.detect_ms),
                    "people": self.people, "last_frame_at": iso(self.last_frame_t), "last_error": self.last_error,
                    "frame_size": list(self.frame_size) if self.frame_size else None,
                    "latency_ms": None if self.latency_ms is None else round(self.latency_ms),
                    "detector": self.detector, "device": self.device, "source_fps": self.source_fps}

    # -- processing ------------------------------------------------------------------------------------------
    def process(self, frame: np.ndarray, t_capture: float, detector: Any) -> FrameResult:
        with self._process_lock:
            return self._process(frame, t_capture, detector)

    def _process(self, frame: np.ndarray, t_capture: float, detector: Any) -> FrameResult:
        cfg = self.cfg
        st = cfg.settings
        if self._reset_prefix is not None:
            self.tracker.reset(self._reset_prefix)
            self._reset_prefix = None
        h, w = frame.shape[:2]
        boxes: list[Any] = []
        detect_ms = None
        warning = None
        if detector is None:
            warning = NO_DETECTOR
        else:
            t0 = time.perf_counter()
            try:
                boxes = detector.detect(frame, conf=st["conf_threshold"], max_det=st["max_people"])
            except Exception as e:
                log.warning("person detection failed on camera %s: %s", self.camera_id, e)
                warning = f"person detection failed: {e}"[:300]
            detect_ms = (time.perf_counter() - t0) * 1000.0
        roi = st.get("roi")
        if roi and boxes:
            import cv2

            poly = np.asarray(roi, np.float32)
            feet = to_calibration_px(cfg.geom, [b.foot for b in boxes], (w, h))
            boxes = [b for b, (fx, fy) in zip(boxes, feet)
                     if cv2.pointPolygonTest(poly, (float(fx), float(fy)), False) >= 0]
        tracked = self.tracker.update(boxes, t_capture)
        floors = floor_points(cfg.geom, [tb.foot for tb in tracked], (w, h)) if tracked else np.zeros((0, 2))
        items: list[Item] = []
        roles: list[str | None] = []
        detections = []
        for tb, (x, y) in zip(tracked, floors):
            role = None
            floor = None
            if not math.isnan(x) and (cfg.zones is None or cfg.zones.inside(x, y)):
                role = (cfg.zones.role(x, y, cfg.geom.level_id, st["default_role"]) if cfg.zones is not None
                        else st["default_role"])
                floor = [round(float(x), 3), round(float(y), 3)]
                if tb.confirmed:
                    items.append((tb.id, float(x), float(y), role, round(tb.score, 3), cfg.geom.level_id))
            roles.append(role)
            detections.append({"id": tb.id, "bbox": [round(v, 1) for v in tb.as_list()], "score": round(tb.score, 3),
                               "floor": floor})
        if cfg.geom.calibrated:
            publish(cfg.geom, items)
        t_pub = time.time()
        with self._lock:
            self.seq += 1
            seq = self.seq
            self.last_frame = (seq, frame)
            want_fast = t_pub < self.preview_wanted_until
        if t_pub - self._last_preview >= 1.0 / (PREVIEW_MAX_FPS if want_fast else PREVIEW_IDLE_FPS):
            self._last_preview = t_pub
            roi_scale = (1.0, 1.0)
            if roi and cfg.geom.image_size:
                roi_scale = (cfg.geom.image_size[0] / w, cfg.geom.image_size[1] / h)
            try:
                img = render_preview(frame, tracked, roles, blur=bool(st["privacy_blur"]),
                                     have_detector=detector is not None, roi=roi, roi_scale=roi_scale)
                pv = Preview(encode_jpeg(img, 75), t_pub, seq, img.shape[1], img.shape[0])
            except Exception as e:  # pragma: no cover - defensive
                log.warning("preview rendering failed on camera %s: %s", self.camera_id, e)
                pv = None
            if pv is not None:
                with self._lock:
                    self.preview = pv
        with self._lock:
            if self._last_done is not None and t_pub > self._last_done:
                inst = 1.0 / (t_pub - self._last_done)
                self.fps = inst if self.fps is None else 0.8 * self.fps + 0.2 * inst
            self._last_done = t_pub
            if detect_ms is not None:
                self.detect_ms = detect_ms if self.detect_ms is None else 0.8 * self.detect_ms + 0.2 * detect_ms
            lat = (t_pub - t_capture) * 1000.0
            self.latency_ms = lat if self.latency_ms is None else 0.8 * self.latency_ms + 0.2 * lat
            self.people = len(tracked)
            self.frame_size = (w, h)
            self.last_frame_t = t_pub
            self.detector = getattr(detector, "name", None) if detector is not None else None
            if self.state not in ("stopped", "waiting_device"):  # a frame finishing after stop/disconnect
                self.state = "running"
                self.last_error = warning
        return FrameResult(seq, t_pub, (w, h), len(tracked), detect_ms, cfg.geom.calibrated, detections, warning)


# ------------------------------------------------------------------------------------------- readers
class SourceWorker:
    """Reader thread of one URL or file camera: keeps the newest frame and hands it to the detection pool."""

    def __init__(self, mgr: CameraStreamManager, pipeline: CameraPipeline, cfg: CamConfig) -> None:
        self.mgr, self.pipeline = mgr, pipeline
        self.source_key = cfg.source_key
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name=f"sdt-cam-{cfg.camera_id[:8]}", daemon=True)
        self.epoch = 0

    @property
    def alive(self) -> bool:
        return self.thread.is_alive()

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def join(self, timeout: float) -> None:
        if self.thread.is_alive() and self.thread is not threading.current_thread():
            self.thread.join(max(timeout, 0.0))

    def _state(self, state: str, error: str | None | object = ..., **kw) -> None:
        if not self.stop_event.is_set():  # a superseded reader must not overwrite the new one's status
            self.pipeline.set_state(state, error, **kw)

    def _run(self) -> None:
        try:
            self._loop()
        except Exception:  # pragma: no cover - the supervisor restarts dead readers
            log.exception("camera reader %s crashed", self.pipeline.camera_id)
            self._state("error", "the camera reader stopped unexpectedly; restarting")

    def _resolve(self, cfg: CamConfig) -> tuple[str | None, bool, str | None]:
        """``(source, is_file, error)``: a local path for files, a re-validated URL for network cameras."""
        if cfg.source == "file":
            if not cfg.file_key:
                return None, True, "upload a video to start this camera"
            try:
                from ..storage import get_storage

                return str(get_storage().local_path(cfg.file_key)), True, None
            except FileNotFoundError:
                return None, True, "the uploaded video is missing; upload it again"
        from .urlcheck import CameraUrlError, validate_camera_url

        try:
            return validate_camera_url(cfg.url or ""), False, None
        except CameraUrlError as e:
            return None, False, str(e)

    def _wait(self, seconds: float) -> bool:
        return self.stop_event.wait(seconds)

    def _loop(self) -> None:
        backoff = 1.0
        single = 0  # consecutive connections that delivered exactly one frame: a snapshot URL, polled
        while not self.stop_event.is_set():
            cfg = self.pipeline.cfg
            source, is_file, error = self._resolve(cfg)
            if source is None:
                self._state("error", error, clear=True)
                if self._wait(BACKOFF_MAX_S):
                    return
                continue
            if single < 2:
                self._state("connecting", clear=True)
            cap = open_capture(source, is_file)
            if cap is None:
                self._state("error", "could not open the video file" if is_file else
                            "could not connect to the camera (check the URL, credentials and network); retrying")
                if self._wait(backoff):
                    return
                backoff = min(backoff * 2.0, BACKOFF_MAX_S)
                continue
            try:
                frames = self._read(cap, is_file, new_epoch=single < 2)
            finally:
                cap.release()
            if self.stop_event.is_set():
                return
            if is_file:
                if frames == 0:
                    self._state("error", "the video has no decodable frames", clear=True)
                    if self._wait(BACKOFF_MAX_S):
                        return
                elif not self.pipeline.cfg.settings.get("loop", True):
                    self._state("stopped", "the video ended (looping is off)", clear=True)
                    while not self.stop_event.is_set() and not self.pipeline.cfg.settings.get("loop", True):
                        self._wait(1.0)
                # else: loop straight away
            elif frames > 0:
                backoff = 1.0
                single = single + 1 if frames == 1 else 0
                if single >= 2:  # e.g. http://camera/snapshot.jpg: one image per request
                    if self._wait(1.0 / self.pipeline.cfg.settings["fps_target"]):
                        return
                    continue
                self._state("connecting", "the stream was interrupted; reconnecting")
                if self._wait(0.5):
                    return
            else:
                single = 0
                self._state("error", "connected, but the camera sent no frames; retrying")
                if self._wait(backoff):
                    return
                backoff = min(backoff * 2.0, BACKOFF_MAX_S)

    def _read(self, cap, is_file: bool, new_epoch: bool = True) -> int:
        import cv2

        if new_epoch:  # new connection or video loop: old tracks must not continue (snapshot polling keeps them)
            self.epoch += 1
            self.pipeline.request_reset(f"{self.epoch}.")
        fps = sane_fps(cap.get(cv2.CAP_PROP_FPS))
        self.pipeline.source_fps = fps
        play_fps = fps or 25.0
        frames = 0
        started = time.monotonic()
        last_submit = -1e9
        while not self.stop_event.is_set():
            if not cap.grab():
                return frames
            frames += 1
            now = time.monotonic()
            st = self.pipeline.cfg.settings
            if now - last_submit >= 1.0 / st["fps_target"] and self.pipeline.try_begin():
                ok, frame = cap.retrieve()
                if ok and frame is not None and not self.stop_event.is_set():
                    last_submit = now
                    self.mgr.submit(self.pipeline, frame, time.time())
                else:
                    self.pipeline.end()
            if is_file:  # play in real time, like a camera would deliver it
                due = started + frames / play_fps
                delay = due - time.monotonic()
                if delay > 0:
                    if self._wait(min(delay, 1.0)):
                        return frames
                elif delay < -1.0:  # fell behind (slow disk/CPU): do not try to catch up
                    started = time.monotonic() - frames / play_fps
        return frames


class PushSession:
    """A browser device pushing JPEG frames for one camera (one session per camera at a time)."""

    _ids = itertools.count(1)

    def __init__(self, mgr: CameraStreamManager, pipeline: CameraPipeline) -> None:
        self.id = next(self._ids)
        self.mgr, self.pipeline = mgr, pipeline
        self.stop_reason: str | None = None   # set → the socket is closed with this reason
        self.frames = 0

    def hello(self, device: str | None, facing: str | None) -> None:
        label = " · ".join(x for x in (str(device or "")[:80].strip(), str(facing or "")[:20].strip()) if x)
        with self.pipeline._lock:
            self.pipeline.device = label or None

    def process_jpeg(self, data: bytes, t_recv: float) -> FrameResult | str:
        """Decode and process one frame (runs on the detection pool). Returns an error text for bad frames."""
        import cv2

        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            return "could not decode the frame; send JPEG images"
        self.frames += 1
        return self.pipeline.process(frame, t_recv, self.mgr.detector())


# ------------------------------------------------------------------------------------------- manager
def _default_detector():
    from ..vision.person_detector import get_person_detector

    return get_person_detector()


class CameraStreamManager:
    """Owns every stream thread, the detection pool, per-camera status and the newest previews."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._pipelines: dict[str, CameraPipeline] = {}
        self._workers: dict[str, SourceWorker] = {}
        self._push: dict[str, PushSession] = {}
        self._applied_at: dict[str, float] = {}
        self._zones: dict[str, tuple[float, SpaceZones | None]] = {}
        self._persisted_errors: dict[str, str | None] = {}
        self._held: set[str] = set()
        self._scope: set[str] | None = None   # only these spaces (tests); None = all
        self._executor: ThreadPoolExecutor | None = None
        self._supervisor: threading.Thread | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._running = False
        self._detector_factory: Callable[[], Any] = _default_detector

    # -- lifecycle -------------------------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._running

    def start(self, spaces: set[str] | None = None) -> None:
        """Start the supervisor. ``spaces`` limits the streams to those spaces (tests use it for isolation)."""
        with self._lock:
            if self._running:
                return
            self._scope = set(spaces) if spaces else None
            self._running = True
            self._stop.clear()
            self._wake.clear()
            self._supervisor = threading.Thread(target=self._supervise, name="sdt-streams", daemon=True)
            self._supervisor.start()
        log.info("camera streams started")

    def stop(self, timeout: float = 5.0) -> None:
        """Stop every reader and the supervisor; joins for at most ``timeout`` seconds in total."""
        with self._lock:
            self._running = False
            self._scope = None
            self._stop.set()
            self._wake.set()
            workers = list(self._workers.values())
            self._workers.clear()
            sup, self._supervisor = self._supervisor, None
            for s in self._push.values():
                s.stop_reason = "the server is shutting down"
            for p in self._pipelines.values():
                if p.cfg.source != "browser":
                    p.set_state("stopped", None, clear=True)
            ex, self._executor = self._executor, None
        for w in workers:
            w.stop()
        deadline = time.monotonic() + timeout
        if sup is not None and sup is not threading.current_thread():
            sup.join(max(0.0, deadline - time.monotonic()))
        for w in workers:
            w.join(deadline - time.monotonic())
        if ex is not None:
            ex.shutdown(wait=False, cancel_futures=True)
        log.info("camera streams stopped")

    def executor(self) -> ThreadPoolExecutor:
        with self._lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="sdt-detect")
            return self._executor

    # -- detector (tests inject a fake) ----------------------------------------------------------------------
    def set_detector_factory(self, factory: Callable[[], Any] | None) -> None:
        self._detector_factory = factory or _default_detector

    def detector(self) -> Any:
        try:
            return self._detector_factory()
        except Exception as e:  # pragma: no cover - defensive
            log.warning("person detector unavailable: %s", e)
            return None

    # -- frames ----------------------------------------------------------------------------------------------
    def submit(self, pipeline: CameraPipeline, frame: np.ndarray, t_capture: float) -> None:
        """Queue a frame for detection; ``pipeline.end()`` runs when it is done."""
        try:
            fut = self.executor().submit(self.run_frame, pipeline, frame, t_capture)
        except RuntimeError:  # pool shut down
            pipeline.end()
            return
        fut.add_done_callback(lambda _f: pipeline.end())

    def run_frame(self, pipeline: CameraPipeline, frame: np.ndarray, t_capture: float) -> FrameResult | None:
        try:
            return pipeline.process(frame, t_capture, self.detector())
        except Exception:  # pragma: no cover - keep the stream alive
            log.exception("processing a frame of camera %s failed", pipeline.camera_id)
            return None

    # -- status & previews -----------------------------------------------------------------------------------
    def runtime(self, camera_id: str) -> dict[str, Any] | None:
        p = self._pipelines.get(camera_id)
        return p.snapshot() if p is not None else None

    def describe(self, cam: Any, row: Any) -> dict[str, Any] | None:
        """The ``stream`` block of a camera's JSON (``cam``/``row`` are ORM objects of the calling request)."""
        if cam.source not in STREAM_SOURCES:
            return None
        enabled = bool(row is not None and row.enabled)
        has_file = bool(row is not None and row.file_key)
        out: dict[str, Any] = {
            "enabled": enabled, "state": "idle", "fps": None, "detect_ms": None, "people": 0, "last_frame_at": None,
            "last_error": row.last_error if row is not None else None, "frame_size": None, "latency_ms": None,
            "detector": None, "has_file": has_file,
            "settings": effective_settings(row.settings if row is not None else None, cam.source), "device": None,
        }
        rt = self.runtime(cam.id)
        if rt is not None:
            out.update({k: v for k, v in rt.items() if k in out})
        if out["detector"] is None:
            from ..vision.person_detector import detector_name

            out["detector"] = detector_name()
        live = rt is not None and rt["state"] in ("connecting", "running", "error")
        if cam.source == "browser":
            if cam.id not in self._push:
                out["state"] = "waiting_device" if enabled else "stopped"
                out["people"] = 0
        elif not enabled:
            out["state"], out["people"] = "stopped", 0
        elif cam.source == "file" and not has_file:
            out["state"], out["last_error"] = "idle", "upload a video to start this camera"
        elif not self._running and not live:
            out["state"] = "idle"
            if get_settings().camera_streams == "off":
                out["last_error"] = "camera streams are turned off on this server (SDT_CAMERA_STREAMS=off)"
        elif rt is None:
            out["state"] = "connecting"
        return out

    def latest_preview(self, camera_id: str) -> Preview | None:
        p = self._pipelines.get(camera_id)
        return p.preview if p is not None else None

    def want_preview(self, camera_id: str) -> None:
        """Somebody watches: render previews at full rate for a while."""
        p = self._pipelines.get(camera_id)
        if p is not None:
            p.preview_wanted_until = time.time() + PREVIEW_DEMAND_S

    def recent_frames(self, camera_id: str, n: int = 15, max_s: float = 8.0) -> list[np.ndarray] | None:
        """Up to ``n`` distinct frames of a running stream collected over ``max_s`` seconds (no second connection to
        the camera). None when the camera is not streaming."""
        p = self._pipelines.get(camera_id)
        if p is None or p.state != "running" or p.cfg.source == "browser":
            return None
        frames: list[np.ndarray] = []
        seen: set[int] = set()
        deadline = time.monotonic() + max_s
        every = max_s / max(n, 1)
        while len(frames) < n and time.monotonic() < deadline:
            last = p.last_frame
            if last is not None and last[0] not in seen:
                seen.add(last[0])
                frames.append(last[1])
            time.sleep(every)
        return frames or None

    @contextmanager
    def hold(self, camera_id: str, timeout: float = 6.0) -> Iterator[None]:
        """Stop the camera's reader (and keep it stopped) while its files are replaced or deleted: Windows cannot
        replace a file another thread has open. Call ``reconcile`` afterwards to restart it."""
        with self._lock:
            self._held.add(camera_id)
            worker = self._workers.pop(camera_id, None)
        if worker is not None:
            worker.stop()
            worker.join(timeout)
        try:
            yield
        finally:
            with self._lock:
                self._held.discard(camera_id)

    # -- browser devices -------------------------------------------------------------------------------------
    def open_push(self, camera_id: str) -> PushSession:
        """Register a device session for a browser camera (an earlier device is disconnected)."""
        cfg = self._load_configs(camera_id).get(camera_id)
        if cfg is None or cfg.source != "browser":
            raise LookupError("not a browser camera")
        with self._lock:
            pipe = self._pipelines.get(camera_id)
            if pipe is None:
                pipe = self._pipelines[camera_id] = CameraPipeline(cfg)
            else:
                pipe.cfg = cfg
            old = self._push.get(camera_id)
            if old is not None:
                old.stop_reason = "another device took over this camera"
            session = PushSession(self, pipe)
            self._push[camera_id] = session
            pipe.request_reset(f"d{session.id}.")
            pipe.set_state("connecting", None, clear=True)
            with pipe._lock:
                pipe.device = None
        return session

    def close_push(self, session: PushSession) -> None:
        with self._lock:
            cam_id = session.pipeline.camera_id
            if self._push.get(cam_id) is session:
                del self._push[cam_id]
                enabled = session.pipeline.cfg.enabled
                session.pipeline.set_state("waiting_device" if enabled else "stopped", clear=True)

    # -- reconciliation --------------------------------------------------------------------------------------
    def reconcile(self, camera_id: str | None = None) -> None:
        """Apply the stored state of one camera now (after create/patch/delete/calibrate/start/stop), or ask the
        supervisor for a full pass."""
        if camera_id is None:
            self._wake.set()
            return
        read_at = time.monotonic()
        try:
            cfg = self._load_configs(camera_id).get(camera_id)
        except Exception:
            log.exception("could not load camera %s", camera_id)
            return
        if cfg is not None and self._scope is not None and cfg.space_id not in self._scope:
            return
        with self._lock:
            self._apply(camera_id, cfg, read_at)

    def _supervise(self) -> None:
        while not self._stop.is_set():
            try:
                self._reconcile_all()
            except Exception:
                log.exception("camera stream reconciliation failed")
            self._wake.wait(SUPERVISE_EVERY_S)
            self._wake.clear()

    def _reconcile_all(self) -> None:
        read_at = time.monotonic()
        cfgs = self._load_configs()
        with self._lock:
            if not self._running:
                return
            for cam_id in set(self._pipelines) | set(self._workers) | set(cfgs):
                self._apply(cam_id, cfgs.get(cam_id), read_at)
        self._persist_errors()

    def _apply(self, cam_id: str, cfg: CamConfig | None, read_at: float) -> None:
        if read_at < self._applied_at.get(cam_id, 0.0):
            return  # an older read must not undo a newer one
        self._applied_at[cam_id] = read_at
        worker = self._workers.get(cam_id)
        if cfg is None:  # deleted, space deleted or no longer a stream source
            if worker is not None:
                worker.stop()
                del self._workers[cam_id]
            session = self._push.pop(cam_id, None)
            if session is not None:
                session.stop_reason = "the camera was removed"
            self._pipelines.pop(cam_id, None)
            self._applied_at.pop(cam_id, None)
            return
        pipe = self._pipelines.get(cam_id)
        if pipe is None:
            pipe = self._pipelines[cam_id] = CameraPipeline(cfg)
        else:
            pipe.cfg = cfg
        if cfg.source == "browser":
            session = self._push.get(cam_id)
            if session is not None and not cfg.enabled:
                session.stop_reason = "the camera was stopped on the Cameras page"
            elif session is None:
                pipe.set_state("waiting_device" if cfg.enabled else "stopped", clear=True)
            return
        if cam_id in self._held:
            return  # files are being replaced; the caller reconciles afterwards
        has_source = bool(cfg.url) if cfg.source == "rtsp" else bool(cfg.file_key)
        want = self._running and cfg.enabled and has_source
        if worker is not None and (not want or worker.source_key != cfg.source_key or not worker.alive):
            worker.stop()
            del self._workers[cam_id]
            worker = None
        if want and worker is None:
            limit = max(get_settings().stream_max_cameras, 0)
            if len(self._workers) >= limit:
                pipe.set_state("error", f"too many camera streams on this server (limit {limit})", clear=True)
                return
            worker = SourceWorker(self, pipe, cfg)
            self._workers[cam_id] = worker
            pipe.set_state("connecting", None, clear=True)
            worker.start()
        elif not want:
            if not cfg.enabled:
                pipe.set_state("stopped", None, clear=True)
            elif not has_source:
                pipe.set_state("idle", "upload a video to start this camera" if cfg.source == "file" else
                               "this camera has no stream URL", clear=True)
            else:
                pipe.set_state("idle", None, clear=True)

    def _space_zones(self, space_id: str) -> SpaceZones | None:
        hit = self._zones.get(space_id)
        now = time.monotonic()
        if hit is not None and now - hit[0] < LAYOUT_TTL_S:
            return hit[1]
        from .hub import load_live_layout

        zones = None
        try:
            layout = load_live_layout(space_id)
            zones = SpaceZones.from_layout(layout) if layout is not None else None
        except Exception as e:  # pragma: no cover - a broken layout must not stop the camera
            log.warning("could not read the plan of space %s: %s", space_id, e)
        self._zones[space_id] = (now, zones)
        return zones

    def _load_configs(self, camera_id: str | None = None) -> dict[str, CamConfig]:
        from sqlalchemy import select

        from ..db import SessionLocal
        from ..models import Camera, CameraStream, Space

        q = (select(Camera, CameraStream, Space.is_private_home)
             .join(Space, Space.id == Camera.space_id)
             .outerjoin(CameraStream, CameraStream.camera_id == Camera.id)
             .where(Space.deleted_at.is_(None), Camera.source.in_(STREAM_SOURCES)))
        if camera_id is not None:
            q = q.where(Camera.id == camera_id)
        elif self._scope is not None:
            q = q.where(Camera.space_id.in_(self._scope))
        with SessionLocal() as db:
            rows = db.execute(q).all()
            out = {}
            for cam, row, private_home in rows:
                settings = effective_settings(row.settings if row is not None else None, cam.source)
                if private_home:
                    settings["privacy_blur"] = True  # previews of private homes are always blurred
                out[cam.id] = CamConfig(
                    camera_id=cam.id, space_id=cam.space_id, name=cam.name, source=cam.source,
                    url=cam.rtsp_url if cam.source == "rtsp" else None,
                    file_key=row.file_key if row is not None and cam.source == "file" else None,
                    enabled=bool(row is not None and row.enabled), settings=settings,
                    geom=CameraGeom.from_camera(cam), zones=None)
        return {k: _with_zones(c, self._space_zones(c.space_id)) for k, c in out.items()}

    def _persist_errors(self) -> None:
        """Write ``last_error`` transitions to ``camera_streams`` (only when they change)."""
        changes = {}
        with self._lock:
            for cam_id, p in self._pipelines.items():
                err = (p.last_error or None) and p.last_error[:500]
                if p.cfg.source != "browser" and self._persisted_errors.get(cam_id, ...) != err:
                    changes[cam_id] = err
        if not changes:
            return
        from ..db import SessionLocal
        from ..models import CameraStream

        try:
            with SessionLocal() as db:
                for cam_id, err in changes.items():
                    row = db.get(CameraStream, cam_id)
                    if row is not None and row.last_error != err:
                        row.last_error = err
                db.commit()
            self._persisted_errors.update(changes)
        except Exception as e:  # pragma: no cover - SQLite busy etc.: retried on the next pass
            log.warning("could not store camera stream errors: %s", e)


def _with_zones(cfg: CamConfig, zones: SpaceZones | None) -> CamConfig:
    from dataclasses import replace

    return replace(cfg, zones=zones)


streams = CameraStreamManager()
