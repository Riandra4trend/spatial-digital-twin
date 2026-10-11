"""Keyframe selection (sharp, well-spaced frames), photo-set keyframes and ArUco scale-marker detection (OpenCV)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .bundle import CaptureBundle, FrameMeta, PipelineError

MAX_SIDE = 1280
DEFAULT_HFOV_DEG = 66.0   # phones' main camera: ~65–70° across the long side
FILM_DIAGONAL_MM = 43.27  # 35 mm film diagonal: f_px = f35 · diagonal_px / 43.27


@dataclass
class Keyframe:
    idx: int
    t: float
    path: Path                     # JPEG of the (resized) frame
    size: tuple[int, int]          # (w, h) of the stored image
    K: np.ndarray                  # intrinsics for the stored image (None when unknown)
    T_wc: np.ndarray | None        # AR pose (OpenCV axes, AR world), if the capture had one
    sharpness: float
    meta: FrameMeta | None = None
    aruco: dict[int, np.ndarray] = field(default_factory=dict)  # marker id -> 4x2 corners (stored-image px)
    person_mask: Path | None = None
    people: int = 0
    brightness: float = 0.0

    def image(self) -> np.ndarray:
        import cv2

        img = cv2.imread(str(self.path), cv2.IMREAD_COLOR)
        if img is None:
            raise PipelineError(f"keyframe {self.idx} is unreadable")
        return img


def sharpness(gray_small: np.ndarray) -> float:
    import cv2

    return float(cv2.Laplacian(gray_small, cv2.CV_32F).var())


def _rot_angle(Ra: np.ndarray, Rb: np.ndarray) -> float:
    c = (np.trace(Ra.T @ Rb) - 1) / 2
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def default_K(w: int, h: int, hfov_deg: float = DEFAULT_HFOV_DEG) -> np.ndarray:
    """Typical phone main camera when intrinsics are unknown. The field of view spans the image's long side, so
    upright portrait frames get the same focal length as landscape ones."""
    f = (max(w, h) / 2) / math.tan(math.radians(hfov_deg) / 2)
    return np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1.0]])


def focal_from_35mm(f35: float, w: int, h: int) -> float:
    return float(f35) * math.hypot(w, h) / FILM_DIAGONAL_MM


def _small_gray(frame: np.ndarray) -> np.ndarray:
    import cv2

    return cv2.cvtColor(cv2.resize(frame, (320, max(1, int(320 * frame.shape[0] / frame.shape[1])))),
                        cv2.COLOR_BGR2GRAY)


def _thumb(frame: np.ndarray, width: int = 320) -> np.ndarray:
    import cv2

    h, w = frame.shape[:2]
    if w <= width:
        return frame.copy()
    return cv2.resize(frame, (width, max(1, int(round(h * width / w)))), interpolation=cv2.INTER_AREA)


def select_keyframes(bundle: CaptureBundle, workdir: Path, max_keyframes: int = 240,
                     progress: Callable[[float, str], None] | None = None,
                     min_translation: float = 0.18, min_rotation: float = 9.0,
                     flow_trigger: float = 0.07, samples: list | None = None,
                     n_samples: int = 24) -> tuple[list[Keyframe], dict]:
    """Single decoding pass: pick the sharpest frame in each motion window.

    ``samples`` (optional list) receives up to ``n_samples`` evenly spaced ``(frame index, thumbnail)`` pairs of the
    input for the Pipeline Lab contact sheet, without a second decoding pass.
    """
    import cv2

    workdir.mkdir(parents=True, exist_ok=True)
    cap = bundle.open_video()
    by_index = bundle.frame_by_index()
    use_poses = bundle.has_poses
    want_depth = bundle.has_depth
    total = max(bundle.frame_count, 1)
    # analyse at most ~3000 frames; the remainder are skipped cheaply with grab()
    step = max(1, total // 3000)
    w, h = bundle.video_size
    scale = min(1.0, MAX_SIDE / max(w, h)) if max(w, h) else 1.0
    kf: list[Keyframe] = []
    stats = {"analysed": 0, "blurry_rejected": 0, "tracking_rejected": 0, "dark_frames": 0}
    sharp_hist: list[float] = []
    best: tuple[float, int, np.ndarray, FrameMeta | None] | None = None  # sharpest frame of the current window
    last_pose: np.ndarray | None = None
    prev_small: np.ndarray | None = None
    accum_flow = 0.0
    sampled: list[tuple[int, np.ndarray]] = []
    sample_stride = 1
    i = -1

    def flush() -> None:
        nonlocal best
        if best is None:
            return
        s, idx, frame, fm = best
        best = None
        med = float(np.median(sharp_hist[-200:])) if sharp_hist else s
        if s < 0.3 * med:
            stats["blurry_rejected"] += 1  # the whole window was motion-blurred
            return
        fh, fw = frame.shape[:2]
        img = frame if scale == 1.0 else cv2.resize(frame, (int(fw * scale), int(fh * scale)), interpolation=cv2.INTER_AREA)
        path = workdir / f"kf_{idx:06d}.jpg"
        cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
        if fm is not None:
            K = fm.K.copy()
            K[:2] *= scale
            T = fm.T_wc
        else:
            K = default_K(img.shape[1], img.shape[0])
            T = None
        kf.append(Keyframe(idx=idx, t=idx / bundle.fps, path=path, size=(img.shape[1], img.shape[0]), K=K, T_wc=T,
                           sharpness=s, meta=fm, brightness=float(img.mean())))

    while True:
        i += 1
        if i % step:
            if not cap.grab():
                break
            continue
        ok, frame = cap.read()
        if not ok:
            break
        stats["analysed"] += 1
        if samples is not None and (stats["analysed"] - 1) % sample_stride == 0:
            sampled.append((i, _thumb(frame)))
            if len(sampled) >= 2 * n_samples:  # keep the samples evenly spaced without knowing the length
                sampled, sample_stride = sampled[::2], sample_stride * 2
        fm = by_index.get(i)
        if use_poses and (fm is None or fm.tracking != "normal"):
            stats["tracking_rejected"] += 1
            continue
        if want_depth and (fm is None or not fm.depth):
            continue  # LiDAR captures: only frames that carry a depth map can become keyframes
        small = _small_gray(frame)
        if small.mean() < 25:
            stats["dark_frames"] += 1
        s = sharpness(small)
        sharp_hist.append(s)
        trigger = False
        if use_poses and fm is not None:
            if last_pose is None:
                trigger = True
            else:
                dt = np.linalg.norm(fm.T_wc[:3, 3] - last_pose[:3, 3])
                dr = _rot_angle(last_pose[:3, :3], fm.T_wc[:3, :3])
                trigger = dt >= min_translation or dr >= min_rotation
        else:
            tiny = cv2.resize(small, (160, max(1, int(160 * small.shape[0] / small.shape[1]))))
            if prev_small is None or prev_small.shape != tiny.shape:
                trigger = True
            else:
                flow = cv2.calcOpticalFlowFarneback(prev_small, tiny, None, 0.5, 2, 13, 2, 5, 1.1, 0)
                accum_flow += float(np.median(np.linalg.norm(flow, axis=2))) / tiny.shape[1]
                trigger = accum_flow >= flow_trigger
            prev_small = tiny
        if trigger:
            flush()
            accum_flow = 0.0
            if use_poses and fm is not None:
                last_pose = fm.T_wc
        if best is None or s > best[0]:
            best = (s, i, frame, fm)
        if progress and stats["analysed"] % 100 == 0:
            progress(min(i / total, 1.0), f"analysed {i} of {total} frames")
    flush()
    cap.release()
    if len(kf) > max_keyframes:
        keep = np.linspace(0, len(kf) - 1, max_keyframes).round().astype(int)
        drop = set(range(len(kf))) - set(keep.tolist())
        for j in drop:
            kf[j].path.unlink(missing_ok=True)
        kf = [kf[j] for j in keep]
    if samples is not None:
        pick = np.unique(np.linspace(0, len(sampled) - 1, min(n_samples, len(sampled))).round().astype(int)) \
            if sampled else []
        samples[:] = [sampled[j] for j in pick]
    stats.update(keyframes=len(kf), median_sharpness=float(np.median(sharp_hist)) if sharp_hist else 0.0,
                 used_poses=use_poses)
    return kf, stats


# ------------------------------------------------------------------------------------------- photo sets
def photo_header(path: Path) -> dict[str, Any]:
    """Upright size (EXIF orientation applied), orientation and 35 mm-equivalent focal length of a photo."""
    from PIL import Image

    with Image.open(path) as im:
        w, h = im.size
        exif = im.getexif()
        orientation = int(exif.get(0x0112, 1) or 1)
        f35 = exif.get_ifd(0x8769).get(0xA405)
    if orientation in (5, 6, 7, 8):
        w, h = h, w
    try:
        f35v = float(f35) if f35 is not None else None
    except (TypeError, ValueError):
        f35v = None
    return {"width": w, "height": h, "orientation": orientation,
            "f35": f35v if f35v is not None and 8.0 <= f35v <= 400.0 else None}


def decode_photo(path: Path, max_side: int | None = None) -> np.ndarray | None:
    """Decodes a photo upright (OpenCV applies the EXIF orientation). Large JPEGs are decoded at 1/2, 1/4 or 1/8
    resolution (libjpeg DCT scaling) when that still leaves at least ``max_side`` pixels on the long side."""
    import cv2

    data = np.fromfile(str(path), np.uint8)
    if data.size == 0:
        return None
    flag = cv2.IMREAD_COLOR
    if max_side:
        try:
            hdr = photo_header(path)
            long_side = max(hdr["width"], hdr["height"])
        except Exception:  # noqa: BLE001 - let OpenCV try on its own
            long_side = 0
        for factor, reduced in ((8, cv2.IMREAD_REDUCED_COLOR_8), (4, cv2.IMREAD_REDUCED_COLOR_4),
                                (2, cv2.IMREAD_REDUCED_COLOR_2)):
            if long_side and long_side / factor >= max_side:
                flag = reduced
                break
    img = cv2.imdecode(data, flag)
    return img if img is not None and img.size else None


def select_photo_keyframes(bundle: CaptureBundle, workdir: Path, max_keyframes: int = 240,
                           progress: Callable[[float, str], None] | None = None) -> tuple[list[Keyframe], dict]:
    """Every readable photo becomes a keyframe (very blurred ones are dropped).

    Photos are re-encoded with ``cv2.imwrite`` (which strips EXIF, including GPS) at most ``MAX_SIDE`` pixels.
    Intrinsics: EXIF 35 mm-equivalent focal length, else ``capture_hints.hfov_deg``, else a typical phone field of
    view. No poses: ``T_wc`` is None. ``idx`` is the photo's position in the set.
    """
    import cv2

    workdir.mkdir(parents=True, exist_ok=True)
    hints = bundle.capture_hints
    try:
        hint_hfov = float(hints["hfov_deg"]) if hints.get("hfov_deg") else None
    except (TypeError, ValueError):
        hint_hfov = None
    stats: dict[str, Any] = {"analysed": 0, "blurry_rejected": 0, "tracking_rejected": 0, "dark_frames": 0,
                             "unreadable": 0, "photos": len(bundle.photos),
                             "focal_source": {"exif": 0, "hint": 0, "default": 0}}
    cand: list[Keyframe] = []
    n = len(bundle.photos)
    for i, path in enumerate(bundle.photos):
        try:
            f35 = photo_header(path)["f35"]
        except Exception:  # noqa: BLE001 - unreadable header: decoding decides
            f35 = None
        img = decode_photo(path, MAX_SIDE)
        if img is None:
            stats["unreadable"] += 1
            continue
        stats["analysed"] += 1
        h, w = img.shape[:2]
        s = min(1.0, MAX_SIDE / max(w, h))
        if s < 1.0:
            img = cv2.resize(img, (max(1, int(round(w * s))), max(1, int(round(h * s)))), interpolation=cv2.INTER_AREA)
        h, w = img.shape[:2]
        out = workdir / f"kf_{i:06d}.jpg"
        cv2.imwrite(str(out), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
        if f35:
            f = focal_from_35mm(f35, w, h)
            K = np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1.0]])
            stats["focal_source"]["exif"] += 1
        elif hint_hfov:
            K = default_K(w, h, hint_hfov)
            stats["focal_source"]["hint"] += 1
        else:
            K = default_K(w, h)
            stats["focal_source"]["default"] += 1
        small = _small_gray(img)
        if small.mean() < 25:
            stats["dark_frames"] += 1
        cand.append(Keyframe(idx=i, t=float(i), path=out, size=(w, h), K=K, T_wc=None, sharpness=sharpness(small),
                             brightness=float(img.mean())))
        if progress:
            progress((i + 1) / max(n, 1), f"read {i + 1} of {n} photos")
    kf = cand
    if len(cand) >= 3:
        # people pick their photos: drop only the badly blurred ones (a plain wall is legitimately soft)
        med = float(np.median([k.sharpness for k in cand]))
        kf = [k for k in cand if k.sharpness >= 0.15 * med]
        kept = {k.idx for k in kf}
        for k in cand:
            if k.idx not in kept:
                k.path.unlink(missing_ok=True)
        stats["blurry_rejected"] = len(cand) - len(kf)
    if len(kf) > max_keyframes:
        keep = np.linspace(0, len(kf) - 1, max_keyframes).round().astype(int)
        drop = set(range(len(kf))) - set(keep.tolist())
        for j in drop:
            kf[j].path.unlink(missing_ok=True)
        kf = [kf[j] for j in keep]
    stats.update(keyframes=len(kf), median_sharpness=float(np.median([k.sharpness for k in cand])) if cand else 0.0,
                 used_poses=False)
    return kf, stats


ARUCO_DICTS = {"DICT_4X4_50": "DICT_4X4_50", "DICT_5X5_100": "DICT_5X5_100", "DICT_6X6_250": "DICT_6X6_250",
               "DICT_ARUCO_ORIGINAL": "DICT_ARUCO_ORIGINAL"}


def detect_aruco(keyframes: list[Keyframe], dictionary: str = "DICT_4X4_50", marker_id: int | None = None) -> int:
    """Finds the printed scale marker in keyframes; corners refined to sub-pixel. Returns detections."""
    import cv2

    if not hasattr(cv2, "aruco"):
        return 0
    d = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, ARUCO_DICTS.get(dictionary, "DICT_4X4_50")))
    params = cv2.aruco.DetectorParameters()
    params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    det = cv2.aruco.ArucoDetector(d, params)
    n = 0
    for k in keyframes:
        gray = cv2.cvtColor(k.image(), cv2.COLOR_BGR2GRAY)
        corners, ids, _ = det.detectMarkers(gray)
        if ids is None:
            continue
        for c, mid in zip(corners, ids.ravel()):
            if marker_id is None or int(mid) == marker_id:
                k.aruco[int(mid)] = c.reshape(4, 2)
                n += 1
    return n
