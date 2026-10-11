"""Reading a capture bundle (docs/CAPTURE_BUNDLE.md) into OpenCV-convention poses and intrinsics.

A bundle is one of: an AR capture (video + frames.jsonl device poses [+ depth.zip]), a plain video (no poses — from a
file upload or recorded in the browser) or a photo set (``photo_NNNN.jpg`` files).
"""
from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .geometry3d import GL_TO_CV

VIDEO_HINT = "Upload an MP4, MOV or WebM video (H.264, HEVC, VP8, VP9 or AV1)."


class PipelineError(Exception):
    """A failure the user can act on (shown on the scan page)."""

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.message, self.hint = message, hint


@dataclass
class FrameMeta:
    index: int
    t: float
    T_wc: np.ndarray            # camera-to-world, OpenCV camera axes, AR world (y-up) coordinates
    K: np.ndarray               # 3x3 intrinsics in *video* pixels
    tracking: str = "normal"
    depth: str | None = None
    depth_conf: str | None = None


@dataclass
class CaptureBundle:
    video: Path | None = None
    manifest: dict[str, Any] = field(default_factory=dict)
    frames: list[FrameMeta] = field(default_factory=list)
    depth_zip: Path | None = None
    video_size: tuple[int, int] = (0, 0)
    fps: float = 30.0
    frame_count: int = 0
    photos: list[Path] = field(default_factory=list)  # photo sets: the photos in upload order (photo_0001 …)
    kind: str = "phone_capture"                        # phone_capture | video_upload | photo_set
    orientation_auto: bool = False  # plain videos are decoded upright (rotation metadata); AR captures keep sensor axes
    _zip: zipfile.ZipFile | None = None

    @property
    def has_poses(self) -> bool:
        return sum(1 for f in self.frames if f.tracking == "normal") >= 10

    @property
    def has_depth(self) -> bool:
        return self.depth_zip is not None and sum(1 for f in self.frames if f.depth) >= 5

    @property
    def depth_source(self) -> str | None:
        d = self.manifest.get("depth") or {}
        return d.get("source") if self.has_depth else None

    @property
    def is_photo_set(self) -> bool:
        return bool(self.photos) and self.video is None

    @property
    def capture_hints(self) -> dict[str, Any]:
        """Optional hints from the uploader (``hfov_deg``, ``camera_height_m``, ``source``)."""
        h = self.manifest.get("capture_hints")
        return h if isinstance(h, dict) else {}

    def frame_by_index(self) -> dict[int, FrameMeta]:
        return {f.index: f for f in self.frames}

    def open_video(self):
        """``cv2.VideoCapture`` of the bundle video with this bundle's orientation handling."""
        return open_video(self.video, self.orientation_auto)

    def read_depth(self, fm: FrameMeta) -> tuple[np.ndarray, np.ndarray | None] | None:
        """Depth in metres (float32) and confidence (0/1/2) for a frame, at the depth sensor resolution."""
        import cv2

        if not fm.depth or self.depth_zip is None:
            return None
        if self._zip is None:
            self._zip = zipfile.ZipFile(self.depth_zip)
        try:
            raw = self._zip.read(fm.depth)
        except KeyError:
            return None
        d = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_UNCHANGED)
        if d is None or d.dtype != np.uint16:
            return None
        depth = d.astype(np.float32) / 1000.0
        depth[d == 0] = np.nan
        conf = None
        if fm.depth_conf:
            try:
                c = cv2.imdecode(np.frombuffer(self._zip.read(fm.depth_conf), np.uint8), cv2.IMREAD_UNCHANGED)
                conf = c if c is not None and c.shape == d.shape else None
            except KeyError:
                conf = None
        return depth, conf

    def close(self) -> None:
        if self._zip is not None:
            self._zip.close()
            self._zip = None


def parse_pose(values: list[float], layout: str, convention: str) -> np.ndarray:
    a = np.asarray(values, dtype=np.float64)
    if a.size != 16 or not np.all(np.isfinite(a)):
        raise ValueError("pose must be 16 finite numbers")
    T = a.reshape(4, 4, order="F" if layout == "column_major_4x4" else "C")
    if abs(T[3, 3] - 1.0) > 1e-3 or np.abs(T[3, :3]).max() > 1e-3:
        raise ValueError("pose is not an affine transform")
    R = T[:3, :3]
    if abs(np.linalg.det(R) - 1.0) > 0.05:
        raise ValueError("pose rotation is not orthonormal")
    if convention == "opengl":
        T = T @ GL_TO_CV
    return T


def open_video(path: Path | str, orientation_auto: bool = False):
    """Opens a video. ``orientation_auto`` applies the container's rotation metadata (portrait phone videos come out
    upright); AR captures keep it off so frames stay in the sensor orientation their intrinsics refer to."""
    import cv2

    cap = cv2.VideoCapture(str(path))
    if hasattr(cv2, "CAP_PROP_ORIENTATION_AUTO"):
        cap.set(cv2.CAP_PROP_ORIENTATION_AUTO, 1 if orientation_auto else 0)
    return cap


def video_info(cap, max_seconds: float | None = None, consumed: int = 0) -> dict[str, Any]:
    """Size, frame rate, frame count and duration of an opened video (``consumed``: frames already read).

    Browser recordings (MediaRecorder WebM) carry no duration or frame count (OpenCV reports fps 1000 and a count
    of -9.2e18); then the frames are counted by grabbing to the end (or to ``max_seconds``) and the frame rate is
    derived from the timestamps. The capture is left at an undefined position.
    """
    import cv2

    w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    raw = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    frames = int(raw) if np.isfinite(raw) and 0 < raw < 1e8 else 0
    counted = False
    if not (0 < fps <= 240) or frames <= 0:
        counted, frames, last_ms = True, consumed, 0.0
        limit_ms = (max_seconds * 1000.0 + 1000.0) if max_seconds else None
        while cap.grab():
            frames += 1
            pos = float(cap.get(cv2.CAP_PROP_POS_MSEC) or 0.0)
            last_ms = max(last_ms, pos)
            if limit_ms is not None and last_ms > limit_ms:
                break
        span = last_ms / 1000.0
        fps = (frames - 1) / span if frames > 1 and span > 0 else (fps if 0 < fps <= 240 else 30.0)
        fps = float(min(max(fps, 1.0), 240.0))
        duration = max(span, frames / fps) if frames else 0.0
    else:
        duration = frames / fps
    return {"width": w, "height": h, "fps": fps, "frames": frames, "duration_s": duration, "counted": counted}


def find_video(files: dict[str, Path]) -> Path | None:
    for name, path in files.items():
        if name.lower() in ("video.mp4", "video.mov", "video.webm"):
            return path
    return None


def load_bundle(files: dict[str, Path], manifest: dict[str, Any] | None, kind: str | None = None) -> CaptureBundle:
    from ..services.uploads import PHOTO_NAME_RE

    manifest = manifest or {}
    if "manifest.json" in files and not manifest:
        manifest = json.loads(files["manifest.json"].read_text(encoding="utf-8"))
    photos = [files[n] for n in sorted(files) if PHOTO_NAME_RE.match(n)]
    video = find_video(files)
    if kind == "photo_set" or (video is None and photos):
        if not photos:
            raise PipelineError("the photo set has no photos", "Upload at least one JPEG, PNG or WebP photo.")
        return CaptureBundle(video=None, manifest=manifest, photos=photos, kind="photo_set", fps=0.0,
                             frame_count=len(photos))
    if video is None:
        raise PipelineError("the scan has no video file", VIDEO_HINT)
    fj = files.get("frames.jsonl")
    plain = fj is None  # no device poses: decode upright like a video player would
    cap = open_video(video, orientation_auto=plain)
    try:
        if not cap.isOpened():
            raise PipelineError("the video could not be decoded", VIDEO_HINT)
        info = video_info(cap)
    finally:
        cap.release()
    w, h, fps = info["width"], info["height"], info["fps"] or 30.0
    bundle = CaptureBundle(video=video, manifest=manifest, video_size=(w, h), fps=fps, frame_count=info["frames"],
                           depth_zip=files.get("depth.zip"), kind=kind or ("video_upload" if plain else "phone_capture"),
                           orientation_auto=plain)
    if fj is None:
        return bundle
    layout = manifest.get("pose_layout", "column_major_4x4")
    convention = manifest.get("pose_convention", "opengl")
    bad = 0
    with open(fj, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                T = parse_pose(rec["pose"], layout, convention)
                fx, fy, cx, cy = (float(v) for v in rec["intrinsics"])
                iw, ih = rec.get("image_size") or (w, h)
                if (iw, ih) != (w, h):
                    if (iw, ih) == (h, w):
                        raise PipelineError("the video is rotated relative to the AR intrinsics",
                                            "Record with the capture app (sensor orientation) or re-export the video.")
                    sx, sy = w / float(iw), h / float(ih)
                    fx, cx, fy, cy = fx * sx, cx * sx, fy * sy, cy * sy
                K = np.array([[fx, 0, cx], [0, fy, cy], [0, 0, 1.0]])
                bundle.frames.append(FrameMeta(index=int(rec["i"]), t=float(rec.get("t", rec["i"] / fps)), T_wc=T, K=K,
                                               tracking=str(rec.get("tracking", "normal")), depth=rec.get("depth"),
                                               depth_conf=rec.get("depth_conf")))
            except PipelineError:
                raise
            except (ValueError, KeyError, TypeError):
                bad += 1
    if bundle.frames and bad / (bad + len(bundle.frames)) > 0.2:
        raise PipelineError(f"{bad} pose records are invalid", "Re-record the walkthrough with the capture app.")
    return bundle
