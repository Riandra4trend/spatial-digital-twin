"""Pipeline Lab: a stage-by-stage record of what the scan pipeline did, with real intermediate pictures.

``LabRecorder`` stores small artifacts (JPEG previews, PLY point clouds, JSON) under
``scans/{scan_id}/lab/{stage}/{name}.{ext}`` and keeps the index of the ten stages in ``scan.quality["lab"]``,
rewritten in a short session at every stage start and end so the Lab page can poll it::

    {"version": 1, "run_id": job id, "started_at": "…Z",
     "stages": [{"name", "title", "status": pending|running|done|failed|skipped, "started_at", "duration_s",
                 "summary", "metrics", "verdict": good|ok|weak|fail|None, "notes", "artifacts": [
                     {"kind": image|points|trajectory|chart|plan|json, "key", "label", "width", "height", "count"}]}],
     "verdict": {"level": works|partial|failed, "headline", "reasons", "next_steps", "score"} | None}

Privacy (DT-FR-05): a picture that may show people is anonymised before it is stored (faces blurred with YuNet,
the head region of every detected person blurred) and is only stored at all when a face or person model is
installed; otherwise the stage gets the note "previews hidden". Depth maps, plots and top-down maps cannot show
anyone and are always stored. Recording never fails a scan: a broken preview is logged and skipped.

The ``record_*`` helpers turn the pipeline's intermediate data into those artifacts and return the stage summary
(``{"summary", "metrics", "verdict", "notes"}``) for :meth:`LabRecorder.stage_end`.
"""
from __future__ import annotations

import copy
import functools
import json as _json
import logging
import math
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable

import numpy as np

from ..db import SessionLocal
from ..models import Scan

log = logging.getLogger("sdt.lab")

STAGES: tuple[tuple[str, str], ...] = (
    ("ingest", "Reading your capture"),
    ("keyframes", "Picking the sharpest frames"),
    ("masking", "Hiding people & faces"),
    ("reconstruction", "Finding camera positions & depth"),
    ("fusion", "Building the 3D point cloud"),
    ("scale", "Finding the floor & real-world scale"),
    ("structure", "Tracing walls, doors & windows"),
    ("objects", "Spotting furniture"),
    ("assets", "Packaging the 3D twin"),
    ("review", "Quality check"),
)
STAGE_TITLES = dict(STAGES)
PRIVACY_NOTE = "Previews hidden: install the face/person models to see real frames here (people are blurred first)."
URL_BUCKET_S = 3600  # signed URLs stay identical for an hour so a polling page does not re-download every image

# drawing palette (BGR): deep ink background, warm accents
BG = (34, 27, 24)
PANEL = (52, 44, 40)
TEXT = (240, 238, 234)
FLOOR = (86, 74, 62)
DENSITY = (150, 214, 255)
OUTLINE = (110, 226, 255)
WALL = (205, 205, 210)
DOOR = (96, 128, 255)
WINDOW = (245, 205, 120)
PASSAGE = (150, 235, 160)
CAMERA = (235, 160, 210)
OBJECT = (160, 120, 255)
GOOD = (130, 215, 120)
WARN = (70, 175, 255)
BAD = (96, 100, 245)
PEOPLE = (90, 110, 255)


# ------------------------------------------------------------------------------------------- index helpers
def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def pending_stage(name: str) -> dict[str, Any]:
    return {"name": name, "title": STAGE_TITLES[name], "status": "pending", "started_at": None, "duration_s": None,
            "summary": None, "metrics": {}, "verdict": None, "notes": [], "artifacts": []}


def empty_index(run_id: str | None = None) -> dict[str, Any]:
    return {"version": 1, "run_id": run_id, "started_at": None, "stages": [pending_stage(n) for n, _ in STAGES],
            "verdict": None}


def safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(name)).strip("._")[:48] or "item"


def jsonable(obj: Any) -> Any:
    """JSON-safe copy (numpy scalars/arrays, tuples, NaN → None)."""
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [jsonable(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return jsonable(obj.tolist())
    if isinstance(obj, (bool, np.bool_)):
        return bool(obj)
    if isinstance(obj, (int, np.integer)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        f = float(obj)
        return f if math.isfinite(f) else None
    if obj is None or isinstance(obj, str):
        return obj
    return str(obj)


def ply_bytes(P: np.ndarray, C_rgb: np.ndarray | None = None) -> bytes:
    """Binary little-endian PLY: x y z float32 (+ red green blue uchar)."""
    P = np.asarray(P, np.float32).reshape(-1, 3)
    props = [("x", "<f4"), ("y", "<f4"), ("z", "<f4")]
    if C_rgb is not None:
        props += [("red", "u1"), ("green", "u1"), ("blue", "u1")]
    arr = np.empty(len(P), dtype=props)
    arr["x"], arr["y"], arr["z"] = P[:, 0], P[:, 1], P[:, 2]
    if C_rgb is not None:
        C = np.asarray(C_rgb, np.uint8).reshape(-1, 3)
        arr["red"], arr["green"], arr["blue"] = C[:, 0], C[:, 1], C[:, 2]
    names = {"<f4": "float", "u1": "uchar"}
    header = ["ply", "format binary_little_endian 1.0", f"element vertex {len(P)}"]
    header += [f"property {names[t]} {n}" for n, t in props]
    header.append("end_header")
    return ("\n".join(header) + "\n").encode("ascii") + arr.tobytes()


def _safe(fn: Callable) -> Callable:
    """The Lab is diagnostic: a preview that cannot be built is logged and skipped, never fails the scan."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception:  # noqa: BLE001
            log.exception("Pipeline Lab: %s failed", fn.__name__)
            return None

    return wrapper


# ------------------------------------------------------------------------------------------- recorder
class LabRecorder:
    """Records stages and artifacts of one pipeline run (see the module docstring)."""

    def __init__(self, scan_id: str, store: Any = None, enabled_images: bool = False, *, run_id: str | None = None,
                 anonymiser: Callable[[np.ndarray], np.ndarray] | None = None, persist: bool = True) -> None:
        if store is None:
            from ..storage import get_storage

            store = get_storage()
        self.scan_id, self.store, self.enabled_images = scan_id, store, enabled_images
        self.anonymiser, self.persist = anonymiser, persist
        self.index = empty_index(run_id)
        self.current: str | None = None
        self._t0: dict[str, float] = {}
        self.prefix = f"scans/{scan_id}/lab"

    # ---- index
    def stage(self, name: str) -> dict[str, Any]:
        for st in self.index["stages"]:
            if st["name"] == name:
                return st
        raise KeyError(f"unknown Pipeline Lab stage {name!r}")

    def snapshot(self) -> dict[str, Any]:
        return copy.deepcopy(self.index)

    def flush(self) -> None:
        """Publishes the index in ``scan.quality["lab"]`` (a new dict: JSON columns do not track mutation)."""
        if not self.persist:
            return
        try:
            with SessionLocal() as db:
                scan = db.get(Scan, self.scan_id)
                if scan is None:
                    return
                scan.quality = {**(scan.quality or {}), "lab": self.snapshot()}
                db.commit()
        except Exception:  # noqa: BLE001
            log.exception("could not save the Pipeline Lab index of scan %s", self.scan_id)

    def begin(self) -> None:
        """A fresh run: drop the previous run's artifacts and publish the all-pending timeline."""
        try:
            self.store.delete_prefix(self.prefix + "/")
        except Exception:  # noqa: BLE001
            log.warning("could not clear %s", self.prefix)
        self.index["started_at"] = now_iso()
        self.flush()

    def stage_start(self, name: str) -> None:
        if self.current and self.current != name and self.stage(self.current)["status"] == "running":
            self._close(self.stage(self.current), "done")
        st = self.stage(name)
        st.update(status="running", started_at=now_iso(), duration_s=None)
        self._t0[name] = time.perf_counter()
        self.current = name
        self.flush()

    def stage_end(self, name: str, status: str = "done", summary: str | None = None,
                  metrics: dict[str, Any] | None = None, verdict: str | None = None, notes: list[str] | None = None,
                  *, flush: bool = True) -> None:
        st = self.stage(name)
        self._close(st, status)
        if summary is not None:
            st["summary"] = summary
        if metrics:
            st["metrics"] = {**st["metrics"], **jsonable(metrics)}
        if verdict is not None:
            st["verdict"] = verdict
        for n in notes or []:
            self.note(name, n)
        if self.current == name:
            self.current = None
        if flush:
            self.flush()

    def end(self, name: str, info: dict[str, Any] | None, *, flush: bool = True, **override: Any) -> None:
        """``stage_end`` with the dict a ``record_*`` helper returned (None when the helper failed)."""
        kw = {k: v for k, v in (info or {}).items() if k in ("summary", "metrics", "verdict", "notes", "status")}
        kw.update(override)
        self.stage_end(name, flush=flush, **kw)

    def _close(self, st: dict[str, Any], status: str) -> None:
        t0 = self._t0.pop(st["name"], None)
        if t0 is not None:
            st["duration_s"] = round(time.perf_counter() - t0, 2)
        st["status"] = status

    def note(self, stage: str, text: str) -> None:
        st = self.stage(stage)
        if text and text not in st["notes"]:
            st["notes"].append(text)

    def set_verdict(self, verdict: dict[str, Any] | None) -> None:
        self.index["verdict"] = jsonable(verdict)

    def stopped_stage(self) -> str | None:
        """Where a run stopped: the running stage, else a stage already marked failed, else the next pending one."""
        if self.current:
            return self.current
        failed = [s["name"] for s in self.index["stages"] if s["status"] == "failed"]
        if failed:
            return failed[-1]
        return next((s["name"] for s in self.index["stages"] if s["status"] == "pending"), None)

    def finish_failed(self, verdict: dict[str, Any], *, summary: str | None = None, notes: list[str] | None = None,
                      status: str = "failed") -> str | None:
        """Ends a run that stopped: the stage that stopped gets ``status`` (a stage the pipeline already marked
        failed keeps its own summary), every stage that never ran is skipped. Returns that stage. Does not flush."""
        name = self.stopped_stage()
        if name is not None:
            st = self.stage(name)
            if st["status"] == "failed" and self.current != name:
                for n in notes or []:
                    self.note(name, n)
            else:
                self.stage_end(name, status, summary=summary, notes=notes,
                               verdict="fail" if status == "failed" else None, flush=False)
        for st in self.index["stages"]:
            if st["status"] in ("pending", "running"):
                st["status"] = "skipped"
        self.current = None
        self.set_verdict(verdict)
        return name

    # ---- artifacts
    def key(self, stage: str, name: str, ext: str) -> str:
        return f"{self.prefix}/{stage}/{safe_name(name)}.{ext}"

    def _add(self, stage: str, entry: dict[str, Any]) -> dict[str, Any]:
        st = self.stage(stage)
        arts = st["artifacts"]
        for i, a in enumerate(arts):
            if a["key"] == entry["key"]:  # same file written again (e.g. re-expressed in the plan frame)
                arts[i] = entry
                break
        else:
            arts.append(entry)
        if st["status"] != "running":  # late artifact of a finished stage: publish it now
            self.flush()
        return entry

    def _anonymise(self, img: np.ndarray, people: Any = None) -> np.ndarray:
        if people is None and self.anonymiser is not None:
            return self.anonymiser(img)
        from .masking import get_blurrer, get_segmenter

        if people is None:
            seg = get_segmenter()
            people = seg(img) if seg.available else None
        mask = people.person_mask if people is not None and getattr(people, "people", 0) else None
        boxes = getattr(people, "boxes", None) if people is not None else None
        out, _ = get_blurrer().blur(img, mask, boxes=boxes)
        return out

    def image(self, stage: str, name: str, img: np.ndarray | bytes | None, label: str, max_side: int = 1024,
              blur: bool = True, *, people: Any = None, anonymised: bool = False, kind: str = "image",
              extra: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Stores a JPEG (q85). ``blur=True``: the picture may show people — it is stored only when the face/person
        models are installed, after anonymisation (``people`` = known detections for exactly this picture;
        ``anonymised=True`` when the caller already blurred it). ``blur=False``: nobody can be visible (depth maps,
        plots, top-down maps)."""
        import cv2

        try:
            if img is None:
                return None
            arr = cv2.imdecode(np.frombuffer(img, np.uint8), cv2.IMREAD_COLOR) if isinstance(img, (bytes, bytearray)) \
                else img
            if arr is None or arr.size == 0:
                return None
            if arr.ndim == 2:
                arr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
            if blur:
                if not self.enabled_images:
                    self.note(stage, PRIVACY_NOTE)
                    return None
                if not anonymised:
                    arr = self._anonymise(arr, people)
            arr = fit(arr, max_side)
            ok, buf = cv2.imencode(".jpg", arr, [cv2.IMWRITE_JPEG_QUALITY, 85])
            if not ok:
                return None
            key = self.store.put_bytes(self.key(stage, name, "jpg"), buf.tobytes(), "image/jpeg")
            return self._add(stage, {"kind": kind, "key": key, "label": label, "width": int(arr.shape[1]),
                                     "height": int(arr.shape[0]), "count": None, **jsonable(extra or {})})
        except Exception:  # noqa: BLE001
            log.exception("Pipeline Lab: image %s/%s failed", stage, name)
            return None

    def points(self, stage: str, name: str, P: np.ndarray, C_bgr: np.ndarray | None, label: str,
               max_points: int = 150_000, *, extra: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Stores a coloured point cloud as a binary PLY (randomly thinned to ``max_points``)."""
        try:
            P = np.asarray(P, np.float64).reshape(-1, 3)
            C = None if C_bgr is None else np.asarray(C_bgr).reshape(-1, 3)
            ok = np.isfinite(P).all(1)
            P, C = P[ok], (C[ok] if C is not None else None)
            if len(P) > max_points:
                sel = np.sort(np.random.default_rng(0).choice(len(P), max_points, replace=False))
                P, C = P[sel], (C[sel] if C is not None else None)
            data = ply_bytes(P, C[:, ::-1] if C is not None else None)
            key = self.store.put_bytes(self.key(stage, name, "ply"), data, "application/octet-stream")
            return self._add(stage, {"kind": "points", "key": key, "label": label, "width": None, "height": None,
                                     "count": int(len(P)), **jsonable(extra or {})})
        except Exception:  # noqa: BLE001
            log.exception("Pipeline Lab: points %s/%s failed", stage, name)
            return None

    def json(self, stage: str, name: str, data: Any, label: str, kind: str = "json", *,
             extra: dict[str, Any] | None = None) -> dict[str, Any] | None:
        try:
            payload = jsonable(data)
            key = self.store.put_bytes(self.key(stage, name, "json"),
                                       _json.dumps(payload, separators=(",", ":")).encode("utf-8"), "application/json")
            count = None
            if kind == "trajectory" and isinstance(payload, dict):
                count = len(payload.get("cameras") or [])
            elif isinstance(payload, list):
                count = len(payload)
            return self._add(stage, {"kind": kind, "key": key, "label": label, "width": None, "height": None,
                                     "count": count, **jsonable(extra or {})})
        except Exception:  # noqa: BLE001
            log.exception("Pipeline Lab: json %s/%s failed", stage, name)
            return None


# ------------------------------------------------------------------------------------------- drawing
def fit(img: np.ndarray, max_side: int) -> np.ndarray:
    import cv2

    h, w = img.shape[:2]
    s = max_side / max(h, w)
    if s >= 1:
        return img
    return cv2.resize(img, (max(1, round(w * s)), max(1, round(h * s))), interpolation=cv2.INTER_AREA)


def _letterbox(img: np.ndarray, w: int, h: int) -> np.ndarray:
    import cv2

    ih, iw = img.shape[:2]
    s = min(w / iw, h / ih)
    nw, nh = max(1, int(round(iw * s))), max(1, int(round(ih * s)))
    cell = np.full((h, w, 3), BG, np.uint8)
    small = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
    y0, x0 = (h - nh) // 2, (w - nw) // 2
    cell[y0:y0 + nh, x0:x0 + nw] = small[:, :, :3] if small.ndim == 3 else small[:, :, None]
    return cell


def text(img: np.ndarray, s: str, org: tuple[int, int], scale: float = 0.45, color=TEXT, thick: int = 1) -> None:
    """ASCII label with a dark halo (cv2's Hershey fonts have no Unicode)."""
    import cv2

    s = s.encode("ascii", "replace").decode("ascii")
    cv2.putText(img, s, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), thick + 2, cv2.LINE_AA)
    cv2.putText(img, s, org, cv2.FONT_HERSHEY_SIMPLEX, scale, color, thick, cv2.LINE_AA)


def contact_sheet(tiles: list[np.ndarray], captions: list[str] | None = None, bars: list[float] | None = None,
                  width: int = 1024, gap: int = 4) -> np.ndarray | None:
    """Grid of thumbnails (letterboxed, so portrait and landscape mix), optional captions and 0–1 bars."""
    import cv2

    tiles = [t for t in tiles if t is not None and t.size]
    n = len(tiles)
    if n == 0:
        return None
    cols = n if n <= 4 else (4 if n <= 12 else 6)
    rows = math.ceil(n / cols)
    ar = float(np.clip(np.median([t.shape[0] / t.shape[1] for t in tiles]), 0.5, 1.6))
    tw = (width - gap * (cols + 1)) // cols
    th = int(round(tw * ar))
    bar_h = 7 if bars is not None else 0
    sheet = np.full((gap + rows * (th + bar_h + gap), width, 3), BG, np.uint8)
    for k, t in enumerate(tiles):
        r, c = divmod(k, cols)
        x0, y0 = gap + c * (tw + gap), gap + r * (th + bar_h + gap)
        sheet[y0:y0 + th, x0:x0 + tw] = _letterbox(t, tw, th)
        if bars is not None and k < len(bars):
            v = float(np.clip(bars[k], 0.0, 1.0))
            cv2.rectangle(sheet, (x0, y0 + th + 2), (x0 + tw - 1, y0 + th + bar_h - 1), PANEL, -1)
            col = GOOD if v >= 0.5 else (WARN if v >= 0.25 else BAD)
            cv2.rectangle(sheet, (x0, y0 + th + 2), (x0 + max(1, int((tw - 1) * v)), y0 + th + bar_h - 1), col, -1)
        if captions and k < len(captions) and captions[k]:
            text(sheet, captions[k], (x0 + 5, y0 + 15), 0.42)
    return sheet


def colorize_depth(depth: np.ndarray, valid: np.ndarray | None = None,
                   min_width: int = 480) -> tuple[np.ndarray | None, float, float]:
    """TURBO colour map (near = warm, far = blue) between the 2nd and 98th percentile; invalid pixels dark."""
    import cv2

    d = np.asarray(depth, np.float32)
    ok = np.isfinite(d) & (d > 0)
    if valid is not None and valid.shape == d.shape:
        ok &= valid.astype(bool)
    if ok.sum() < 50:
        return None, 0.0, 0.0
    lo, hi = (float(v) for v in np.percentile(d[ok], [2, 98]))
    hi = max(hi, lo + 1e-3)
    norm = np.where(ok, np.clip((np.nan_to_num(d) - lo) / (hi - lo), 0, 1), 0)
    img = cv2.applyColorMap((255 * (1 - norm)).astype(np.uint8), cv2.COLORMAP_TURBO)
    img[~ok] = BG
    if img.shape[1] < min_width:
        s = min_width / img.shape[1]
        img = cv2.resize(img, (min_width, int(round(img.shape[0] * s))), interpolation=cv2.INTER_NEAREST)
    return img, lo, hi


def draw_matches(img1: np.ndarray, img2: np.ndarray, p1: np.ndarray, p2: np.ndarray, inliers: np.ndarray,
                 max_lines: int = 160) -> np.ndarray:
    """Two frames side by side; green lines = matches consistent with one camera motion, red = rejected."""
    import cv2

    gap = 8
    h1, w1 = img1.shape[:2]
    h2, w2 = img2.shape[:2]
    canvas = np.full((max(h1, h2), w1 + gap + w2, 3), BG, np.uint8)
    canvas[:h1, :w1] = (img1 * 0.8).astype(np.uint8)
    canvas[:h2, w1 + gap:] = (img2 * 0.8).astype(np.uint8)
    rng = np.random.default_rng(0)
    inl = np.flatnonzero(inliers)
    out = np.flatnonzero(~inliers)
    inl = rng.choice(inl, min(len(inl), int(max_lines * 0.8)), replace=False) if len(inl) else inl
    out = rng.choice(out, min(len(out), max_lines - len(inl)), replace=False) if len(out) else out
    for idx, col, th in ((out, BAD, 1), (inl, GOOD, 1)):
        for k in idx:
            a = (int(p1[k, 0]), int(p1[k, 1]))
            b = (int(p2[k, 0]) + w1 + gap, int(p2[k, 1]))
            cv2.line(canvas, a, b, col, th, cv2.LINE_AA)
            cv2.circle(canvas, a, 3, col, -1, cv2.LINE_AA)
            cv2.circle(canvas, b, 3, col, -1, cv2.LINE_AA)
    return canvas


class TopDown:
    """Maps plan coordinates (metres, z up) to pixels of a top-down picture with +y pointing up."""

    def __init__(self, xy: np.ndarray, cell: float = 0.02, max_px: int = 1400, pad: float = 0.4) -> None:
        xy = np.asarray(xy, float).reshape(-1, 2)
        xy = xy[np.isfinite(xy).all(1)]
        if len(xy) == 0:
            xy = np.zeros((1, 2))
        lo = np.percentile(xy, 0.5, axis=0) - pad
        hi = np.percentile(xy, 99.5, axis=0) + pad
        ext = np.maximum(hi - lo, 1.0)
        self.m = max(cell, float(ext.max()) / max_px)
        self.x0, self.y1 = float(lo[0]), float(lo[1] + ext[1])
        self.w, self.h = int(math.ceil(ext[0] / self.m)), int(math.ceil(ext[1] / self.m))

    def px(self, xy: Any) -> np.ndarray:
        xy = np.asarray(xy, float).reshape(-1, 2)
        return np.stack([(xy[:, 0] - self.x0) / self.m, (self.y1 - xy[:, 1]) / self.m], 1)

    def ipx(self, xy: Any) -> np.ndarray:
        return np.round(self.px(xy)).astype(np.int32)

    def meta(self) -> dict[str, Any]:
        return {"frame": "plan", "m_per_px": round(self.m, 5), "origin": [round(self.x0, 4), round(self.y1, 4)],
                "flip_y": True}


def density_image(td: TopDown, P: np.ndarray, floor_band: float = 0.12, top: float | None = None) -> np.ndarray:
    """Top-down picture: floor coverage in a muted tone, everything above the floor as warm density
    (walls are the brightest lines because every height of a wall lands on the same pixels)."""
    import cv2

    img = np.full((td.h, td.w, 3), BG, np.uint8)
    if len(P) == 0:
        return img
    uv = np.floor(td.px(P[:, :2])).astype(np.int64)
    inb = (uv[:, 0] >= 0) & (uv[:, 0] < td.w) & (uv[:, 1] >= 0) & (uv[:, 1] < td.h)
    z = P[:, 2]
    floor = inb & (z < floor_band)
    above = inb & (z >= floor_band) & (z < (top if top else np.inf))
    fl = np.zeros((td.h, td.w), np.float32)
    np.add.at(fl, (uv[floor, 1], uv[floor, 0]), 1.0)
    fl = cv2.dilate(fl, np.ones((3, 3), np.uint8))
    img[fl > 0] = FLOOR
    den = np.zeros((td.h, td.w), np.float32)
    np.add.at(den, (uv[above, 1], uv[above, 0]), 1.0)
    if den.max() > 0:
        den = cv2.dilate(den, np.ones((3, 3), np.uint8))
        ref = float(np.percentile(den[den > 0], 99)) or 1.0
        a = np.clip(np.log1p(den) / np.log1p(ref), 0, 1)[..., None]
        img = (img * (1 - a) + np.array(DENSITY, np.float32) * a).astype(np.uint8)
    return img


def opening_segment(wall: Any, op: Any) -> tuple[np.ndarray, np.ndarray] | None:
    a, b = np.asarray(wall.a, float), np.asarray(wall.b, float)
    L = float(np.linalg.norm(b - a))
    if L < 1e-6:
        return None
    d = (b - a) / L
    c = a + d * float(op.offset)
    return c - d * float(op.width) / 2, c + d * float(op.width) / 2


def draw_scale_bar(img: np.ndarray, td: TopDown) -> None:
    import cv2

    length = 1.0 if td.m * img.shape[1] < 12 else 2.0
    px = int(round(length / td.m))
    x0, y0 = 14, img.shape[0] - 16
    cv2.rectangle(img, (x0 - 8, y0 - 14), (min(x0 + px + 60, img.shape[1] - 1), min(y0 + 10, img.shape[0] - 1)),
                  BG, -1)
    cv2.line(img, (x0, y0), (x0 + px, y0), TEXT, 2, cv2.LINE_AA)
    for x in (x0, x0 + px):
        cv2.line(img, (x, y0 - 5), (x, y0 + 5), TEXT, 2, cv2.LINE_AA)
    text(img, f"{length:g} m", (x0 + px + 8, y0 + 5), 0.45)


def draw_plan(img: np.ndarray, td: TopDown, st: Any = None, cams_xy: np.ndarray | None = None) -> np.ndarray:
    """Outline, walls, doors (coral), windows (blue), open passages (green) and the camera path."""
    import cv2

    out = img.copy()
    if cams_xy is not None and len(cams_xy):
        pts = td.ipx(cams_xy)
        cv2.polylines(out, [pts.reshape(-1, 1, 2)], False, CAMERA, 1, cv2.LINE_AA)
        for p in pts:
            cv2.circle(out, (int(p[0]), int(p[1])), 2, CAMERA, -1, cv2.LINE_AA)
        cv2.circle(out, (int(pts[0][0]), int(pts[0][1])), 6, CAMERA, 2, cv2.LINE_AA)
    if st is not None:
        wmap = {}
        for w in st.walls:
            wmap[w.id] = w
            th = max(2, int(round(float(w.thickness) / td.m)))
            a, b = td.ipx([w.a, w.b])
            cv2.line(out, (int(a[0]), int(a[1])), (int(b[0]), int(b[1])), WALL, th, cv2.LINE_AA)
        if st.polygon is not None and len(st.polygon) >= 3:
            cv2.polylines(out, [td.ipx(st.polygon).reshape(-1, 1, 2)], True, OUTLINE, 2, cv2.LINE_AA)
        for op in st.openings:
            w = wmap.get(op.wall_id)
            seg = opening_segment(w, op) if w is not None else None
            if seg is None:
                continue
            a, b = td.ipx(np.array(seg))
            col = DOOR if op.kind == "door" else (WINDOW if op.kind == "window" else PASSAGE)
            th = max(4, int(round(float(w.thickness) / td.m)) + 3)
            cv2.line(out, (int(a[0]), int(a[1])), (int(b[0]), int(b[1])), col, th, cv2.LINE_AA)
    draw_scale_bar(out, td)
    return out


def _obb_corners(cx: float, cy: float, w: float, d: float, rot: float) -> np.ndarray:
    c, s = math.cos(rot), math.sin(rot)
    R = np.array([[c, -s], [s, c]])
    loc = np.array([[-w / 2, -d / 2], [w / 2, -d / 2], [w / 2, d / 2], [-w / 2, d / 2]])
    return loc @ R.T + [cx, cy]


def histogram_chart(z: np.ndarray, *, bin_m: float = 0.02, floor: float = 0.0,
                    ceiling: float | None = None) -> dict[str, Any]:
    z = np.asarray(z, float)
    z = z[np.isfinite(z)]
    if len(z) == 0:
        return {"type": "histogram", "bin_m": bin_m, "values": [], "origin_m": 0.0,
                "marks": {"floor": floor, "ceiling": ceiling}}
    lo = max(float(np.percentile(z, 0.5)) - 0.1, -1.0)
    hi = min(float(np.percentile(z, 99.5)) + 0.1, 8.0)
    lo = math.floor(lo / bin_m) * bin_m
    edges = np.arange(lo, max(hi, lo + bin_m) + bin_m, bin_m)
    hist, edges = np.histogram(z, bins=edges)
    return {"type": "histogram", "bin_m": bin_m, "values": hist.astype(int).tolist(), "origin_m": round(float(edges[0]), 4),
            "marks": {"floor": round(floor, 3), "ceiling": round(ceiling, 3) if ceiling else None},
            "unit": "m", "x_label": "height above the floor (m)", "y_label": "points on horizontal surfaces"}


# ------------------------------------------------------------------------------------------- geometry helpers
def upright_transform(rec: Any) -> np.ndarray:
    """Rotation (4x4) putting a reconstruction roughly z-up before the floor is found: the AR world is y-up; an
    SfM frame is levelled with the mean camera 'down' axis (photos are upright after the EXIF fix)."""
    from .geometry3d import Y_UP_TO_Z_UP, rotation_between

    T = np.eye(4)
    if rec.world == "ar":
        T[:3, :3] = Y_UP_TO_Z_UP[:3, :3]
        return T
    if not rec.views:
        return T
    down = np.mean([v.T_wc[:3, 1] for v in rec.views], axis=0)
    if np.linalg.norm(down) >= 0.3:
        T[:3, :3] = rotation_between(-down / np.linalg.norm(down), np.array([0.0, 0.0, 1.0]))
    return T


def trajectory_json(rec: Any, T: np.ndarray, frame: str) -> dict[str, Any]:
    """Camera centres ``p`` and viewing directions ``d`` (unit) per registered view, ordered by input index ``i``
    (photo position or video frame number; ``t`` = seconds into the video)."""
    R = np.asarray(T[:3, :3], float)
    s = float(np.cbrt(abs(np.linalg.det(R)))) or 1.0
    cams = []
    for v in sorted(rec.views, key=lambda v: v.kf.idx):
        c = R @ v.T_wc[:3, 3] + T[:3, 3]
        d = (R / s) @ v.T_wc[:3, 2]
        d = d / (np.linalg.norm(d) or 1.0)
        cams.append({"i": int(v.kf.idx), "t": round(float(v.kf.t), 3), "p": np.round(c, 4).tolist(),
                     "d": np.round(d, 4).tolist()})
    return {"cameras": cams, "method": rec.method, "frame": frame, "up": "z",
            "units": "m" if frame == "plan" else ("m" if rec.metric else "relative")}


# ------------------------------------------------------------------------------------------- stage recorders
def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def frame_name(kf: Any, photos: bool) -> str:
    """How a keyframe is called in labels: photos by their 1-based position, video frames by frame number."""
    return f"Photo {kf.idx + 1}" if photos else f"Frame #{kf.idx}"


@_safe
def record_input(lab: LabRecorder, bundle: Any, kind: str, upload_quality: dict[str, Any]) -> dict[str, Any]:
    from .frames import decode_photo

    data: dict[str, Any] = {"kind": kind, "poses": bundle.has_poses, "depth": bundle.has_depth,
                            "depth_source": bundle.depth_source, "device": bundle.manifest.get("device"),
                            "capture_hints": bundle.capture_hints or None}
    notes: list[str] = []
    if bundle.is_photo_set:
        n = len(bundle.photos)
        probes = upload_quality.get("photos") or []
        data.update(photos=n, files=[p.get("name") for p in probes] or [p.name for p in bundle.photos])
        pick = np.unique(np.linspace(0, n - 1, min(24, n)).round().astype(int))
        tiles, caps = [], []
        for j in pick:
            img = decode_photo(bundle.photos[int(j)], 320)
            if img is not None:
                tiles.append(fit(img, 320))
                caps.append(f"#{int(j) + 1}")
        sheet = contact_sheet(tiles, caps)
        lab.image("ingest", "input_sheet", sheet, f"Your {n} photos" if n <= 24 else f"24 of your {n} photos")
        mp = [p["width"] * p["height"] / 1e6 for p in probes if p.get("width")]
        with_f = sum(1 for p in probes if p.get("f35"))
        summary = _plural(n, "photo")
        if probes:
            w, h = probes[0]["width"], probes[0]["height"]
            summary += f" · {w}×{h}" + ("" if all((p["width"], p["height"]) == (w, h) for p in probes) else " and others")
        metrics = {"photos": n, "megapixels": round(float(np.median(mp)), 1) if mp else None, "with_focal": with_f}
        verdict = "good" if n >= 20 else ("ok" if n >= 8 else "weak")
        if n < 8:
            notes.append("Real multi-view 3D needs about 20–60 overlapping photos; with fewer the result is an estimate.")
    else:
        w, h = bundle.video_size
        dur = bundle.frame_count / max(bundle.fps, 1e-6)
        data["video"] = {"width": w, "height": h, "fps": round(bundle.fps, 2), "frames": bundle.frame_count,
                         "duration_s": round(dur, 2), "upright": bundle.orientation_auto}
        summary = f"Video {w}×{h} · {dur:.0f} s · {bundle.fps:.0f} fps"
        if bundle.has_poses:
            summary += " · device poses"
        if bundle.has_depth:
            summary += f" · {bundle.depth_source or 'sensor'} depth"
        metrics = {"width": w, "height": h, "fps": round(bundle.fps, 2), "frames": bundle.frame_count,
                   "duration_s": round(dur, 1), "poses": bundle.has_poses, "depth": bundle.has_depth}
        verdict = "good" if bundle.has_poses or dur >= 20 else ("ok" if dur >= 8 else "weak")
        if not bundle.has_poses:
            notes.append("No device poses: camera positions are recovered from the images alone.")
    lab.json("ingest", "input", data, "Input summary")
    return {"summary": summary, "metrics": metrics, "verdict": verdict, "notes": notes}


@_safe
def record_video_samples(lab: LabRecorder, samples: list[tuple[int, np.ndarray]], fps: float) -> None:
    if not samples:
        return

    def ts(i: int) -> str:
        s = i / max(fps, 1e-6)
        return f"{int(s // 60)}:{int(s % 60):02d}"

    sheet = contact_sheet([t for _, t in samples], [ts(i) for i, _ in samples])
    lab.image("ingest", "input_sheet", sheet, "Frames from your video")


@_safe
def record_keyframes(lab: LabRecorder, kfs: list[Any], stats: dict[str, Any], photos: bool) -> dict[str, Any]:
    import cv2

    n = len(kfs)
    show = [kfs[int(j)] for j in np.unique(np.linspace(0, n - 1, min(40, n)).round().astype(int))] if n else []
    top = max((k.sharpness for k in kfs), default=1.0) or 1.0
    tiles = [cv2.imread(str(k.path), cv2.IMREAD_REDUCED_COLOR_4) for k in show]
    sheet = contact_sheet(tiles, [f"#{k.idx + 1}" if photos else f"#{k.idx}" for k in show],
                          bars=[k.sharpness / top for k in show])
    lab.image("keyframes", "sheet", sheet, "Kept frames (bar = sharpness)" if not photos else "Usable photos (bar = sharpness)")
    blurry = int(stats.get("blurry_rejected", 0))
    notes = []
    if photos:
        total = int(stats.get("photos", n))
        summary = f"{n} of {total} photos usable"
        verdict = "good" if n >= 20 else ("ok" if n >= 8 else "weak")
        if blurry:
            notes.append(f"{_plural(blurry, 'badly blurred photo')} skipped.")
        fs = stats.get("focal_source") or {}
        if fs.get("default"):
            notes.append(f"{_plural(int(fs['default']), 'photo')} without a focal length: assumed a typical phone "
                         "main camera (66° field of view).")
    else:
        summary = f"{n} of {stats.get('analysed', 0)} frames kept"
        verdict = "good" if n >= 30 else ("ok" if n >= 12 else "weak")
        if blurry:
            notes.append(f"{blurry} motion-blurred {'stretch' if blurry == 1 else 'stretches'} of the video skipped.")
        if stats.get("tracking_rejected"):
            notes.append(f"{stats['tracking_rejected']} frames had no reliable device tracking.")
    metrics = {"kept": n, "analysed": stats.get("analysed"), "blurry_rejected": blurry,
               "dark": stats.get("dark_frames"), "median_sharpness": round(float(stats.get("median_sharpness") or 0), 1)}
    return {"summary": summary, "metrics": metrics, "verdict": verdict, "notes": notes}


@_safe
def record_masking(lab: LabRecorder, kfs: list[Any], dets: dict[int, Any], seg: Any, blur: Any,
                   people_frames: int, photos: bool = False) -> dict[str, Any]:
    import cv2

    if not seg.available and not blur.available:
        return {"status": "skipped", "summary": "No person or face detector is installed",
                "notes": [PRIVACY_NOTE, "People could not be removed from the 3D model."]}
    ranked = sorted(kfs, key=lambda k: -getattr(dets.get(k.idx), "people", 0))
    chosen = [k for k in ranked if getattr(dets.get(k.idx), "people", 0)][:3]
    if len(chosen) < 3 and kfs:
        for j in np.linspace(0, len(kfs) - 1, 3).round().astype(int):
            k = kfs[int(j)]
            if len(chosen) < 3 and all(k.idx != c.idx for c in chosen):
                chosen.append(k)
    for j, kf in enumerate(chosen):
        fd = dets.get(kf.idx)
        n_people = int(getattr(fd, "people", 0) or 0)
        mask = fd.person_mask if n_people else None
        boxes = getattr(fd, "boxes", None) if fd is not None else None
        img, _ = blur.blur(kf.image(), mask, boxes=boxes)
        if mask is not None and mask.any():
            tint = img.copy()
            tint[mask] = PEOPLE
            img = cv2.addWeighted(img, 0.55, tint, 0.45, 0)
            for x1, y1, x2, y2 in boxes or []:
                cv2.rectangle(img, (int(x1), int(y1)), (int(x2), int(y2)), PEOPLE, 2, cv2.LINE_AA)
        if not seg.available:
            label = f"{frame_name(kf, photos)}: faces blurred"
        elif n_people:
            label = f"{frame_name(kf, photos)}: {n_people} {'person' if n_people == 1 else 'people'} masked"
        else:
            label = f"{frame_name(kf, photos)}: nobody found"
        lab.image("masking", f"example_{j + 1}", img, label, anonymised=True)
    name = seg.name if seg.available else None
    summary = (f"People in {people_frames} of {len(kfs)} {'photos' if photos else 'frames'}" if seg.available
               else "Faces blurred; no person detector to mask whole people")
    if seg.available:
        summary += f" · masked with {name}"
    if blur.available:
        summary += " · faces blurred (YuNet)"
    notes = [] if seg.available else ["Without a person detector, people walking by can leave ghosts in the 3D model."]
    return {"summary": summary, "metrics": {"frames_with_people": people_frames, "frames": len(kfs),
                                            "detector": name, "face_blur": blur.available},
            "verdict": "good" if seg.available else "weak", "notes": notes}


def _feature_matches(kf_a: Any, kf_b: Any, mask_a: np.ndarray | None, mask_b: np.ndarray | None,
                     anonymise: Callable[[Any], np.ndarray]) -> tuple[np.ndarray, dict[str, int]] | None:
    import cv2

    def prep(img: np.ndarray, mask: np.ndarray | None):
        s = min(1.0, 960 / max(img.shape[:2]))
        small = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else img
        g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        m = None
        if mask is not None and mask.any():
            keep = ~cv2.resize(mask.astype(np.uint8), (g.shape[1], g.shape[0]), interpolation=cv2.INTER_NEAREST).astype(bool)
            m = keep.astype(np.uint8) * 255
        return g, m, s

    ga, ma, sa = prep(kf_a.image(), mask_a)
    gb, mb, sb = prep(kf_b.image(), mask_b)
    sift = cv2.SIFT_create(nfeatures=2000)
    ka, da = sift.detectAndCompute(ga, ma)
    kb, db = sift.detectAndCompute(gb, mb)
    if da is None or db is None or len(ka) < 8 or len(kb) < 8:
        return None
    flann = cv2.FlannBasedMatcher({"algorithm": 1, "trees": 4}, {"checks": 48})
    good = [p[0] for p in flann.knnMatch(da, db, k=2) if len(p) == 2 and p[0].distance < 0.75 * p[1].distance]
    if len(good) < 8:
        return None
    pa = np.float32([ka[m.queryIdx].pt for m in good]) / sa
    pb = np.float32([kb[m.trainIdx].pt for m in good]) / sb
    na = cv2.undistortPoints(pa.reshape(-1, 1, 2), np.asarray(kf_a.K, np.float64), None).reshape(-1, 2)
    nb = cv2.undistortPoints(pb.reshape(-1, 1, 2), np.asarray(kf_b.K, np.float64), None).reshape(-1, 2)
    f = float(kf_a.K[0, 0] + kf_b.K[0, 0]) / 2
    _, inl = cv2.findEssentialMat(na, nb, np.eye(3), method=getattr(cv2, "USAC_MAGSAC", cv2.RANSAC), prob=0.999,
                                  threshold=1.5 / f)
    inliers = inl.ravel().astype(bool) if inl is not None else np.zeros(len(good), bool)
    img = draw_matches(anonymise(kf_a), anonymise(kf_b), pa, pb, inliers)
    return img, {"matches": len(good), "inliers": int(inliers.sum())}


def _rec_items(lab: LabRecorder, rec: Any) -> int:
    """Visual material a reconstruction backend attached (``Reconstruction.lab``): dicts with ``kind`` (image,
    points, json, chart, trajectory, plan), ``name``, ``label`` and the payload in ``image``/``bgr`` (BGR array or
    JPEG bytes; ``blur`` False when nobody can be visible), ``points`` + ``colors`` (BGR) or ``data``."""
    n = 0
    for i, item in enumerate(getattr(rec, "lab", None) or []):
        if not isinstance(item, dict):
            continue
        payload = next((item[k] for k in ("image", "bgr", "img") if item.get(k) is not None), None)
        kind = item.get("kind") or ("image" if payload is not None else "json")
        name = item.get("name") or f"{rec.method}_{i + 1}"
        label = item.get("label") or str(name).replace("_", " ").capitalize()
        if kind == "image":
            payload = payload if payload is not None else item.get("data")
            ok = lab.image("reconstruction", name, payload, label, blur=bool(item.get("blur", True)),
                           max_side=int(item.get("max_side", 1400)))
        elif kind == "points":
            P = item.get("points", item.get("P"))
            ok = lab.points("reconstruction", name, P, item.get("colors", item.get("C")), label) if P is not None else None
        else:
            ok = lab.json("reconstruction", name, item.get("data", item.get("json")), label, kind=kind)
        n += ok is not None
    return n


@_safe
def record_reconstruction(lab: LabRecorder, rec: Any, masks: dict[int, np.ndarray],
                          anonymise: Callable[[Any], np.ndarray], photos: bool = False) -> dict[str, Any]:
    from .quality import METHOD_LABELS

    lab.json("reconstruction", "trajectory", trajectory_json(rec, upright_transform(rec), "upright"), "Camera path",
             kind="trajectory")
    dense = [v for v in rec.views if v.depth is not None]
    metric_units = rec.metric or bool(rec.diagnostics.get("prescale"))
    for j, k in enumerate(np.unique(np.linspace(0, len(dense) - 1, min(4, len(dense))).round().astype(int))
                          if dense else []):
        v = dense[int(k)]
        img, lo, hi = colorize_depth(v.depth, v.valid)
        if img is not None:
            rng = f"{lo:.1f}–{hi:.1f} m" if metric_units else "relative"
            lab.image("reconstruction", f"depth_{j + 1}", img, f"Depth, {frame_name(v.kf, photos).lower()} ({rng})",
                      blur=False)
    items = getattr(rec, "lab", None) or []
    has_matches = any("match" in str(it.get("name", "")) for it in items if isinstance(it, dict))
    match_info = None
    views = sorted(rec.views, key=lambda v: v.kf.idx)
    if not has_matches and len(views) >= 2 and lab.enabled_images:
        k = max(0, len(views) // 2 - 1)
        res = _feature_matches(views[k].kf, views[k + 1].kf, masks.get(views[k].kf.idx), masks.get(views[k + 1].kf.idx),
                               anonymise)
        if res is not None:
            img, match_info = res
            lab.image("reconstruction", "matches", img,
                      f"Feature matches: {match_info['inliers']} of {match_info['matches']} agree with one camera motion",
                      max_side=1400, anonymised=True)
    _rec_items(lab, rec)
    diag = rec.diagnostics or {}
    total = diag.get("total")
    summary = f"{_plural(len(rec.views), 'camera position')}"
    if total:
        summary += f" of {total}"
    summary += f" · {METHOD_LABELS.get(rec.method, rec.method)} · {'dense depth' if rec.dense else 'sparse points'}"
    metrics = {"method": rec.method, "views": len(rec.views), "dense": rec.dense, "world": rec.world,
               "metric": rec.metric, "scale_source": rec.scale_source,
               "sparse_points": int(len(rec.sparse_points)) if rec.sparse_points is not None else None}
    for k in ("registered", "total", "points", "reproj_rms_px", "focal_px", "pairs_verified", "prescale",
              "method_detail"):
        if diag.get(k) is not None:
            metrics[k] = diag[k]
    if match_info:
        metrics.update(match_inliers=match_info["inliers"], matches=match_info["matches"])
    notes = [f"Tried first: {e}" for e in diag.get("fallback_errors") or []]
    if rec.method in ("lidar", "mapanything") and rec.dense:
        verdict = "good"
    elif rec.dense and rec.method != "mono":
        verdict = "ok"
    else:
        verdict = "weak"
    return {"summary": summary, "metrics": metrics, "verdict": verdict, "notes": notes}


@_safe
def record_fusion(lab: LabRecorder, rec: Any, P: np.ndarray, C: np.ndarray, analysis_points: int) -> dict[str, Any]:
    T = upright_transform(rec)
    lab.points("fusion", "cloud", P @ T[:3, :3].T, C, "Point cloud", extra={"frame": "upright", "up": "z"})
    n = len(P)
    summary = f"{n:,} points" + (" fused from the depth maps" if rec.dense else " (sparse structure-from-motion)")
    return {"summary": summary, "metrics": {"points": n, "analysis_points": analysis_points, "dense": rec.dense},
            "verdict": "good" if n >= 200_000 else ("ok" if n >= 30_000 else "weak")}


@_safe
def record_geometry(lab: LabRecorder, rec: Any, T: np.ndarray, P: np.ndarray, C: np.ndarray) -> None:
    """Camera path and point cloud re-expressed in the final plan frame (metres, floor at z = 0)."""
    lab.json("reconstruction", "trajectory", trajectory_json(rec, T, "plan"), "Camera path", kind="trajectory")
    Q = P @ T[:3, :3].T + T[:3, 3]
    lab.points("fusion", "cloud", Q, C, "Point cloud", extra={"frame": "plan", "up": "z"})


@_safe
def record_scale(lab: LabRecorder, rec: Any, al: Any, Pp: np.ndarray, Np: np.ndarray, scale: float,
                 scale_source: str, camera_height_m: float | None) -> dict[str, Any]:
    from .quality import SCALE_LABELS

    horiz = np.abs(Np[:, 2]) > 0.85
    z = Pp[horiz, 2] if horiz.sum() > 100 else Pp[:, 2]
    lab.json("scale", "floor_histogram", histogram_chart(z, ceiling=al.ceiling_height),
             "Heights of horizontal surfaces (floor, tables, ceiling)", kind="chart")
    cams = np.array([v.T_wc[:3, 3] for v in rec.views])
    cam_h = float(np.median(al.apply(cams)[:, 2])) if len(cams) else None
    facts = {"scale_source": scale_source, "factor": scale, "prescale": rec.diagnostics.get("prescale"),
             "camera_height_target_m": camera_height_m if scale_source == "prior" else None,
             "median_camera_height_m": cam_h, "ceiling_height_m": al.ceiling_height, "up": al.diagnostics.get("up"),
             "yaw_deg": al.yaw_deg, "manhattan_strength": al.diagnostics.get("manhattan_strength")}
    lab.json("scale", "facts", facts, "Scale facts")
    summary = f"Scale from {SCALE_LABELS.get(scale_source, scale_source)}"
    if scale_source == "prior" and camera_height_m:
        summary += f" ({camera_height_m:.2f} m)"
    summary += f" · ceiling {al.ceiling_height:.2f} m" if al.ceiling_height else " · ceiling not seen"
    good = scale_source in ("lidar", "aruco", "reference_distance", "device_poses", "manual", "floorplan")
    notes = []
    if scale_source == "prior":
        notes.append("Assumes the camera was held at a typical height; enter one tape-measured distance in review "
                     "for ±2 %.")
    return {"summary": summary, "metrics": {"source": scale_source, "factor": round(float(scale), 4),
                                            "camera_height_m": round(cam_h, 3) if cam_h is not None else None,
                                            "ceiling_m": round(al.ceiling_height, 3) if al.ceiling_height else None},
            "verdict": "good" if good else ("ok" if scale_source == "model" else "weak"), "notes": notes}


def _plan_json(st: Any, cams_xy: np.ndarray) -> dict[str, Any]:
    wmap = {w.id: w for w in st.walls}
    openings = []
    for op in st.openings:
        w = wmap.get(op.wall_id)
        seg = opening_segment(w, op) if w is not None else None
        openings.append({"id": op.id, "wall_id": op.wall_id, "kind": op.kind, "offset": op.offset, "width": op.width,
                         "height": op.height, "sill": op.sill, "a": seg[0].round(4).tolist() if seg else None,
                         "b": seg[1].round(4).tolist() if seg else None})
    return {"outline": np.round(st.polygon, 4).tolist() if st.polygon is not None else [],
            "walls": [{"id": w.id, "a": list(w.a), "b": list(w.b), "thickness": w.thickness, "height": w.height,
                       "kind": w.kind, "confidence": w.confidence} for w in st.walls],
            "openings": openings,
            "columns": [{"id": c.id, "center": list(c.center)} for c in st.columns],
            "ceiling_height": st.ceiling_height, "ceiling_measured": st.ceiling_measured,
            "outline_from": st.diagnostics.get("outline_from"), "cameras": np.round(cams_xy, 3).tolist()}


@_safe
def record_structure(lab: LabRecorder, Pp: np.ndarray, st: Any, cams_xy: np.ndarray) -> dict[str, Any]:
    xy = np.vstack([Pp[:, :2], st.polygon if st.polygon is not None else np.zeros((0, 2)), cams_xy])
    td = TopDown(xy)
    base = density_image(td, Pp, top=st.ceiling_height - 0.1 if st.ceiling_height else None)
    lab.image("structure", "topdown", draw_plan(base, td, st, cams_xy),
              "Top-down view: outline, walls, doors (coral), windows (blue)", max_side=1400, blur=False,
              kind="image", extra=td.meta())
    lab.json("structure", "plan", _plan_json(st, cams_xy), "Floor plan", kind="plan")
    kinds = [op.kind for op in st.openings]
    outline_from = st.diagnostics.get("outline_from")
    summary = (f"{_plural(len(st.walls), 'wall')} · {_plural(kinds.count('door'), 'door')} · "
               f"{_plural(kinds.count('window'), 'window')}")
    if kinds.count("opening"):
        summary += f" · {_plural(kinds.count('opening'), 'opening')}"
    summary += f" · ceiling {st.ceiling_height:.2f} m" + ("" if st.ceiling_measured else " (estimated)")
    from shapely.geometry import Polygon

    area = float(Polygon(st.polygon).area) if st.polygon is not None and len(st.polygon) >= 3 else None
    notes = [] if outline_from == "walls" else [f"Outline inferred from {str(outline_from).replace('_', ' ')}: some "
                                                "walls were not seen clearly."]
    return {"summary": summary, "metrics": {"walls": len(st.walls), "doors": kinds.count("door"),
                                            "windows": kinds.count("window"), "openings": kinds.count("opening"),
                                            "outline_from": outline_from, "floor_area_m2": round(area, 2) if area else None,
                                            "ceiling_m": round(st.ceiling_height, 3)},
            "verdict": "good" if outline_from == "walls" else ("ok" if outline_from in ("walls_clipped", "wall_lines")
                                                               else "weak"), "notes": notes}


@_safe
def record_structure_failure(lab: LabRecorder, Pp: np.ndarray, cams_xy: np.ndarray) -> None:
    td = TopDown(np.vstack([Pp[:, :2], cams_xy]) if len(cams_xy) else Pp[:, :2])
    img = draw_plan(density_image(td, Pp), td, None, cams_xy)
    lab.image("structure", "topdown", img, "Top-down view of the point cloud (no outline found)", max_side=1400,
              blur=False, extra=td.meta())


@_safe
def record_objects(lab: LabRecorder, Pp: np.ndarray, st: Any, objects: list[Any], coverage: float | None,
                   cams_xy: np.ndarray) -> dict[str, Any]:
    import cv2

    xy = np.vstack([Pp[:, :2], st.polygon, cams_xy]) if st.polygon is not None else Pp[:, :2]
    td = TopDown(xy)
    img = draw_plan(density_image(td, Pp, top=st.ceiling_height - 0.1 if st.ceiling_height else None), td, st, None)
    for o in objects:
        corners = td.ipx(_obb_corners(o.center[0], o.center[1], o.size[0], o.size[1], o.rotation))
        cv2.polylines(img, [corners.reshape(-1, 1, 2)], True, OBJECT, 2, cv2.LINE_AA)
        c = td.ipx([o.center])[0]
        text(img, o.category, (int(c[0]) - 18, int(c[1]) + 4), 0.42, OBJECT)
    lab.image("objects", "topdown", img, "Detected furniture (top view)", max_side=1400, blur=False, extra=td.meta())
    rows = [{"key": o.key, "category": o.category, "label": o.label, "center": list(o.center),
             "elevation": o.elevation, "size": list(o.size), "rotation": o.rotation, "confidence": o.confidence,
             "size_confidence": o.size_confidence, "source": o.source} for o in objects]
    lab.json("objects", "objects", rows, "Detected objects")
    counts: dict[str, int] = {}
    for o in objects:
        counts[o.category] = counts.get(o.category, 0) + 1
    summary = _plural(len(objects), "object") + (
        " · " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:4]) if counts else "")
    if coverage is not None:
        summary += f" · {coverage:.0%} of the floor seen"
    return {"summary": summary, "metrics": {"objects": len(objects), "by_category": counts,
                                            "floor_coverage": round(coverage, 3) if coverage is not None else None},
            "verdict": "good" if objects and (coverage or 0) >= 0.8 else ("ok" if objects else None)}


@_safe
def record_assets(lab: LabRecorder, store: Any, assets: dict[str, Any]) -> dict[str, Any]:
    files = []
    for name in ("points", "mesh", "splat_web", "splat_noceiling"):
        key = assets.get(name)
        if isinstance(key, str):
            try:
                files.append({"name": key.rsplit("/", 1)[-1], "asset": name, "bytes": int(store.size(key))})
            except Exception:  # noqa: BLE001
                continue
    data = {"files": files, "splat": assets.get("splat_info"), "photoreal_training": bool(assets.get("splat_input"))}
    lab.json("assets", "sizes", data, "Twin files")
    summary = " · ".join(f"{f['name']} {f['bytes'] / 1e6:.1f} MB" for f in files) or "No files written"
    return {"summary": summary, "metrics": {"files": len(files), "bytes": sum(f["bytes"] for f in files)},
            "verdict": "good" if files else "weak"}


@_safe
def record_review(lab: LabRecorder, report: dict[str, Any], verdict: dict[str, Any]) -> dict[str, Any]:
    lab.json("review", "report", {**report, "verdict": verdict}, "Quality report")
    score = int(report.get("score") or 0)
    warnings = report.get("warnings") or []
    summary = f"Quality score {score} / 100" + (f" · {_plural(len(warnings), 'warning')}" if warnings else "")
    return {"summary": summary, "metrics": {"score": score, "warnings": [w["code"] for w in warnings]},
            "verdict": "good" if score >= 75 else ("ok" if score >= 50 else "weak"),
            "notes": [w["message"] for w in warnings][:6]}


# ------------------------------------------------------------------------------------------- API view
def signed_url(key: str) -> str:
    """Relative ``/api/v1/files/…`` URL (works through any proxy and on the LAN), or an S3 presigned URL. The
    expiry is rounded up to the hour so repeated polls return the same URL and the browser cache keeps working."""
    from ..config import get_settings
    from ..security import sign_file_key
    from ..storage import get_storage

    ttl = get_settings().file_url_ttl_s
    direct = get_storage().presigned_url(key, ttl)
    if direct:
        return direct
    target = (int(time.time()) // URL_BUCKET_S + 1) * URL_BUCKET_S + ttl
    exp, sig = sign_file_key(key, target - int(time.time()))
    if exp != target:  # the clock ticked between the two calls
        exp, sig = sign_file_key(key, target - int(time.time()))
    return f"/api/v1/files/{key}?exp={exp}&sig={sig}"


def lab_capabilities() -> dict[str, Any]:
    from .capabilities import capabilities
    from .masking import face_model_path

    caps = capabilities()
    if caps.get("rfdetr"):
        person = "rf-detr-seg"
    elif "person_detector" in caps:
        person = caps.get("person_detector") or None
    else:
        try:
            from ..vision.person_detector import detector_name

            person = detector_name()
        except Exception:  # noqa: BLE001 - detector module missing or broken
            person = None
    return {"sfm_cpu": bool(caps.get("sfm_cpu", False)), "mono_depth": bool(caps.get("mono_depth", False)),
            "person_detector": person, "face_blur": face_model_path() is not None}


def lab_stages(index: dict[str, Any] | None) -> list[dict[str, Any]]:
    """All ten stages in order (pending when the run has not reached them), with a signed ``url`` per artifact."""
    by_name = {s.get("name"): s for s in (index or {}).get("stages") or [] if isinstance(s, dict)}
    out = []
    for name, _ in STAGES:
        st = {**pending_stage(name), **copy.deepcopy(by_name.get(name) or {})}
        for a in st.get("artifacts") or []:
            if a.get("key"):
                a["url"] = signed_url(a["key"])
        out.append(st)
    return out


def lab_response(scan: Any, job: Any = None, space: Any = None) -> dict[str, Any]:
    """Body of ``GET /scans/{id}/lab``."""
    from ..schemas.api import ScanOut

    q = scan.quality or {}
    index = q.get("lab") if isinstance(q.get("lab"), dict) else None
    scan_out = ScanOut.model_validate(scan).model_dump(mode="json")
    scan_out["quality"] = {k: v for k, v in (scan_out.get("quality") or {}).items() if k != "lab"}
    manifest = scan.manifest or {}
    files = [{"name": f.get("name"), "size": f.get("size")} for f in scan.files or []]
    inp: dict[str, Any] = {"kind": scan.kind, "files": files, "bytes": sum(int(f.get("size") or 0) for f in files)}
    if scan.kind == "photo_set":
        inp["photos"] = q.get("photos") or [{"name": f["name"]} for f in files]
    if isinstance(q.get("video"), dict):
        inp["video"] = q["video"]
    if manifest.get("device"):
        inp["device"] = manifest["device"]
    hints = manifest.get("capture_hints") if isinstance(manifest.get("capture_hints"), dict) else None
    if hints:
        inp["capture_hints"] = hints
    sample = manifest.get("sample")
    if not sample and hints and hints.get("source") == "sample" and space is not None:
        sample = (space.settings or {}).get("sample")
    if sample:
        inp["sample"] = sample
    return {
        "scan": scan_out,
        "job": ({"id": job.id, "status": job.status, "progress": job.progress, "stage": job.stage,
                 "message": job.message} if job is not None else None),
        "input": inp,
        "run_id": index.get("run_id") if index else None,
        "started_at": index.get("started_at") if index else None,
        "stages": lab_stages(index),
        "verdict": index.get("verdict") if index else None,
        "twin_id": scan.twin_id,
        "capabilities": lab_capabilities(),
    }
