"""Resumable chunked uploads for scans (docs/CAPTURE_BUNDLE.md §4) and capture bundle validation."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import zipfile
from pathlib import Path
from typing import Any

from ..config import get_settings
from ..storage import staging_dir

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()

CONTENT_TYPES = {
    "video.mp4": "video/mp4", "video.MP4": "video/mp4", "video.mov": "video/quicktime", "video.MOV": "video/quicktime",
    "video.webm": "video/webm", "video.WEBM": "video/webm",
    "frames.jsonl": "application/x-ndjson", "depth.zip": "application/zip", "manifest.json": "application/json",
}
PHOTO_CONTENT_TYPES = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}

# Photo sets: flat names in upload order (they become storage keys and staging paths, so no path separators).
PHOTO_NAME_RE = re.compile(r"^photo_[0-9]{4}\.(jpe?g|png|webp)$", re.IGNORECASE)
HEIF_NAME_RE = re.compile(r"^photo_[0-9]{4}\.(heic|heif)$", re.IGNORECASE)
HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs", b"mif1", b"msf1", b"avif",
               b"avis"}
HEIC_HINT = ("Export the photos as JPEG (iPhone: Settings › Camera › Formats › Most Compatible, or share them as "
             "JPEG) and upload them again.")
MAX_PHOTOS = 600
PHOTO_MIN_SIDE = 480
PHOTO_MAX_PIXELS = 60_000_000


class UploadError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra


def content_type(name: str) -> str | None:
    if name in CONTENT_TYPES:
        return CONTENT_TYPES[name]
    if PHOTO_NAME_RE.match(name):
        return PHOTO_CONTENT_TYPES.get(name.rsplit(".", 1)[-1].lower())
    return None


def check_scan_files(kind: str, names: list[str]) -> None:
    """Which files each scan kind consists of (raises ``UploadError`` 422 with a ``code`` the UI can act on)."""
    heif = [n for n in names if HEIF_NAME_RE.match(n)]
    if heif:
        raise UploadError(422, "photo_unreadable", f"{heif[0]} is a HEIC/HEIF photo, which cannot be processed",
                          hint=HEIC_HINT, files=heif)
    photos = [n for n in names if PHOTO_NAME_RE.match(n)]
    videos = [n for n in names if n.lower().startswith("video.")]
    if kind == "photo_set":
        if not photos:
            raise UploadError(422, "photos_required", "a photo set needs at least one photo (photo_0001.jpg, …)")
        others = [n for n in names if n not in photos]
        if others:
            raise UploadError(422, "photo_set_files", "a photo set contains only photos; remove " + ", ".join(others[:3]),
                              files=others)
        if len(photos) > MAX_PHOTOS:
            raise UploadError(422, "too_many_photos", f"a photo set holds at most {MAX_PHOTOS} photos")
        return
    if photos:
        raise UploadError(422, "photos_not_allowed", "photos are uploaded as their own scan (kind photo_set)",
                          files=photos[:3])
    if len(videos) != 1:
        raise UploadError(422, "video_required", "exactly one video file (video.mp4, video.mov or video.webm) is required")
    if kind == "phone_capture" and "frames.jsonl" not in names:
        raise UploadError(422, "frames_required", "phone captures must include frames.jsonl (device poses)")


def _lock(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def staging_path(scan_id: str, name: str) -> Path:
    return staging_dir("scans", scan_id) / name


def received_bytes(scan_id: str, name: str) -> int:
    p = staging_path(scan_id, name)
    return p.stat().st_size if p.exists() else 0


def append_chunk(scan_id: str, name: str, declared_size: int, offset: int, data: bytes) -> int:
    s = get_settings()
    if len(data) > s.upload_chunk_size:
        raise UploadError(413, "chunk_too_large", f"chunks are limited to {s.upload_chunk_size} bytes")
    with _lock(f"{scan_id}/{name}"):
        p = staging_path(scan_id, name)
        current = p.stat().st_size if p.exists() else 0
        if offset != current:
            if offset + len(data) == current and offset < current:
                return current  # duplicate of the last chunk (client retried after a lost response)
            raise UploadError(409, "offset_mismatch", "offset does not match the bytes already received",
                              received=current)
        if current + len(data) > declared_size:
            raise UploadError(413, "too_large", "more bytes than the declared file size", received=current)
        with open(p, "ab") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        return current + len(data)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


MANIFEST_REQUIRED = ("format", "version", "platform", "video", "pose_convention", "pose_layout")


def validate_manifest(m: dict[str, Any]) -> list[str]:
    problems = []
    for k in MANIFEST_REQUIRED:
        if k not in m:
            problems.append(f"manifest.{k} is missing")
    if m.get("format") not in (None, "sdt-capture"):
        problems.append("manifest.format must be 'sdt-capture'")
    if m.get("version") not in (None, 1):
        problems.append(f"unsupported manifest version {m.get('version')}")
    if m.get("pose_convention") not in (None, "opengl", "opencv"):
        problems.append("manifest.pose_convention must be 'opengl' or 'opencv'")
    if m.get("pose_layout") not in (None, "column_major_4x4", "row_major_4x4"):
        problems.append("manifest.pose_layout must be column_major_4x4 or row_major_4x4")
    sr = m.get("scale_reference")
    if sr is not None:
        problems += validate_scale_reference(sr)
    return problems


def validate_scale_reference(sr: dict[str, Any]) -> list[str]:
    t = sr.get("type")
    if t == "distance":
        try:
            p1, p2, meters = sr["p1"], sr["p2"], float(sr["meters"])
            if len(p1) != 3 or len(p2) != 3 or not (0.05 < meters < 500):
                return ["scale_reference: p1/p2 must be 3D points and meters within 0.05–500"]
        except (KeyError, TypeError, ValueError):
            return ["scale_reference: distance needs p1, p2 and meters"]
    elif t == "aruco":
        size = sr.get("size_m")
        if not isinstance(size, (int, float)) or not 0.03 <= size <= 2.0:
            return ["scale_reference: aruco size_m must be between 0.03 and 2.0 m"]
        if sr.get("dictionary", "DICT_4X4_50") not in ("DICT_4X4_50", "DICT_5X5_100", "DICT_6X6_250", "DICT_ARUCO_ORIGINAL"):
            return ["scale_reference: unsupported ArUco dictionary"]
    elif t == "manual":
        pass  # set later in the review step
    else:
        return ["scale_reference.type must be 'distance', 'aruco' or 'manual'"]
    return []


def probe_video(path: Path) -> dict[str, Any]:
    """Checks an uploaded video: decodable, long enough, short enough, sharp enough. MP4/MOV/WebM (H.264, HEVC,
    VP8, VP9, AV1), including browser recordings whose WebM header has no duration."""
    from ..pipeline.bundle import open_video, video_info

    s = get_settings()
    cap = open_video(path, orientation_auto=True)
    try:
        if not cap.isOpened():
            raise UploadError(422, "video_unreadable",
                              "the video could not be decoded (supported: MP4, MOV or WebM with H.264, HEVC, VP8, VP9 "
                              "or AV1)")
        ok, frame = cap.read()
        if not ok or frame is None:
            raise UploadError(422, "video_unreadable", "no decodable frames in the video")
        info = video_info(cap, max_seconds=s.max_video_seconds, consumed=1)
    finally:
        cap.release()
    w, h = info["width"] or frame.shape[1], info["height"] or frame.shape[0]
    fps, frames, duration = info["fps"], info["frames"], info["duration_s"]
    if frames > 0 and duration < s.min_video_seconds:
        raise UploadError(422, "video_too_short", f"the video is {duration:.1f} s; record at least {s.min_video_seconds:.0f} s")
    if duration > s.max_video_seconds:
        raise UploadError(422, "video_too_long", f"the video is {duration / 60:.1f} min; the limit is {s.max_video_seconds // 60} min")
    if min(w, h) < 360:
        raise UploadError(422, "video_low_resolution", f"the video is {w}×{h}; at least 640×360 is needed")
    return {"fps": round(fps, 3), "frames": frames, "width": w, "height": h, "duration_s": round(duration, 3)}


def _is_heif(head: bytes) -> bool:
    return len(head) >= 12 and head[4:8] == b"ftyp" and head[8:12] in HEIF_BRANDS


def probe_photo(path: Path, name: str | None = None) -> dict[str, Any]:
    """Checks one photo of a photo set and reads what reconstruction needs: upright size (EXIF orientation applied)
    and the 35 mm-equivalent focal length (EXIF FocalLengthIn35mmFilm) when the camera wrote one."""
    from PIL import Image, UnidentifiedImageError

    from ..pipeline.frames import decode_photo

    name = name or path.name
    with open(path, "rb") as f:
        head = f.read(32)
    if _is_heif(head):
        raise UploadError(422, "photo_unreadable", f"{name} is a HEIC/HEIF/AVIF photo, which cannot be processed",
                          hint=HEIC_HINT, file=name)
    try:
        with Image.open(path) as im:
            w, h = im.size
            exif = im.getexif()
            orientation = int(exif.get(0x0112, 1) or 1)
            f35 = exif.get_ifd(0x8769).get(0xA405)
    except Image.DecompressionBombError:
        raise UploadError(422, "photo_too_large", f"{name} has too many pixels", file=name) from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise UploadError(422, "photo_unreadable", f"{name} is not a readable JPEG, PNG or WebP image",
                          hint=HEIC_HINT, file=name) from None
    if orientation in (5, 6, 7, 8):
        w, h = h, w
    if w * h > PHOTO_MAX_PIXELS:
        raise UploadError(422, "photo_too_large",
                          f"{name} is {w * h / 1e6:.0f} MP; photos are limited to {PHOTO_MAX_PIXELS // 1_000_000} MP",
                          file=name)
    if min(w, h) < PHOTO_MIN_SIDE:
        raise UploadError(422, "photo_too_small",
                          f"{name} is {w}×{h}; photos need at least {PHOTO_MIN_SIDE} px on the short side", file=name)
    img = decode_photo(path, max_side=640)
    if img is None:
        raise UploadError(422, "photo_unreadable", f"{name} could not be decoded", hint=HEIC_HINT, file=name)
    out: dict[str, Any] = {"name": name, "width": int(w), "height": int(h)}
    try:
        f35v = float(f35) if f35 is not None else 0.0
    except (TypeError, ValueError):
        f35v = 0.0
    if 8.0 <= f35v <= 400.0:
        out["f35"] = round(f35v, 1)
    return out


def validate_frames_jsonl(path: Path, max_lines: int = 200_000) -> dict[str, Any]:
    n = bad = normal = depth = 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            n += 1
            if n > max_lines:
                raise UploadError(422, "frames_too_many", "frames.jsonl has too many lines")
            try:
                rec = json.loads(line)
                pose, intr = rec["pose"], rec["intrinsics"]
                if len(pose) != 16 or len(intr) != 4:
                    raise ValueError
                if rec.get("tracking", "normal") == "normal":
                    normal += 1
                if rec.get("depth"):
                    depth += 1
            except (ValueError, KeyError, TypeError):
                bad += 1
    if n == 0:
        raise UploadError(422, "frames_empty", "frames.jsonl is empty")
    if bad / n > 0.05:
        raise UploadError(422, "frames_invalid", f"{bad} of {n} lines in frames.jsonl are malformed")
    return {"frames": n, "tracking_normal": normal, "with_depth": depth, "malformed": bad}


def validate_depth_zip(path: Path) -> dict[str, Any]:
    try:
        with zipfile.ZipFile(path) as z:
            names = [i for i in z.infolist() if not i.is_dir()]
            total = sum(i.file_size for i in names)
            if total > 8 * 1024**3:
                raise UploadError(422, "depth_too_large", "depth.zip expands to more than 8 GB")
            for i in names:
                if i.filename.startswith("/") or ".." in i.filename.split("/"):
                    raise UploadError(422, "depth_unsafe", "depth.zip contains unsafe paths")
            return {"files": len(names), "bytes": total}
    except zipfile.BadZipFile:
        raise UploadError(422, "depth_invalid", "depth.zip is not a valid zip archive") from None
