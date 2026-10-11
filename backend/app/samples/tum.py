"""TUM RGB-D benchmark sequences as real sample data: capture bundles, plain videos, photo sets and ground truth.

TUM conventions this relies on (https://cvg.cit.tum.de/data/datasets/rgbd-dataset/file_formats, checked on fr1_room):

* ``groundtruth.txt``: ``timestamp tx ty tz qx qy qz qw`` at ~100 Hz. Each line is the camera-to-world pose of the
  colour camera's optical centre (OpenCV optical axes: x right, y down, z forward, scalar-last quaternion) in the
  motion-capture world. That world is z-up with its origin near the floor (fr1_room: camera heights 1.19-1.70 m,
  mean camera "down" axis (-0.03, -0.24, -0.85)). The converter detects the up axis from the data anyway.
* ``rgb/<timestamp>.png`` (640x480 RGB) and ``depth/<timestamp>.png`` (uint16, 5000 units per metre, 0 = no data),
  already registered 1:1 to the colour pixels. Inside the .tgz the members are not in time order.
* Intrinsics: the "ROS default" pinhole K = (525, 525, 319.5, 239.5) **without undistortion**. This is TUM's own
  recommendation for the pre-registered depth (undistorting the colour would require re-registering depth) and what
  its tools use; the pipeline is pinhole-only. Freiburg 1's lens distortion is moderate and is left in the images.

Capture bundle mapping (docs/CAPTURE_BUNDLE.md):

* poses are rotated into the backend's y-up AR world, ``T_ar = R_up @ T_tum`` (for a z-up mocap world
  ``R_up = inv(Y_UP_TO_Z_UP)``: (x, y, z) -> (x, z, -y)), written column-major with ``pose_convention: "opencv"``;
* the colour stream is subsampled to ``fps`` by keeping the sharpest frame of each 1/fps time slot; every encoded
  frame gets a frames.jsonl line (frames without ground truth are ``tracking: "not_available"``);
* depth is associated within 20 ms (TUM's ``associate.py`` default) and written as uint16 millimetres
  (``round(raw / 5)``) with a confidence PNG by range (2 up to 2.5 m, 1 up to 4 m, 0 beyond: Kinect noise grows
  with the square of the distance); ``depth.source`` is ``structured_light`` (metric because the mocap poses are);
* the video is MPEG-4 Part 2 (``mp4v``) in ``video.mp4``: the pipeline decodes it, browsers cannot play it.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import tarfile
import tempfile
import zipfile
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

import numpy as np

from ..pipeline.geometry3d import rotation_between, umeyama

log = logging.getLogger("sdt.samples")

ROS_DEFAULT_K = (525.0, 525.0, 319.5, 239.5)
DEPTH_UNITS_PER_M = 5000.0
ASSOC_MAX_DT = 0.02           # s, TUM associate.py / evaluate_ate.py default
GT_MAX_GAP = 0.1              # s, ground truth is interpolated only across gaps up to this
CONF_GOOD_M, CONF_FAIR_M = 2.5, 4.0
F35_DIAGONAL_MM = 43.27       # diagonal of a 36x24 mm frame, for 35 mm-equivalent focal lengths
BUNDLE_FILES = ("video.mp4", "frames.jsonl", "depth.zip", "manifest.json")
TIMESTAMPS_FR1_ROOM = Path(__file__).with_name("data") / "tum_fr1_room_rgb_timestamps.txt"
TUM_DATASET_URL = "https://cvg.cit.tum.de/data/datasets/rgbd-dataset"
TUM_COPYRIGHT = "TUM RGB-D benchmark (Sturm et al., IROS 2012), CC BY 4.0, https://cvg.cit.tum.de/data/datasets/rgbd-dataset"

Progress = Callable[[float, str], None]

_AXES = {"+x": (1.0, 0, 0), "-x": (-1.0, 0, 0), "+y": (0, 1.0, 0), "-y": (0, -1.0, 0), "+z": (0, 0, 1.0),
         "-z": (0, 0, -1.0)}


class ConversionError(RuntimeError):
    """The source is not a usable TUM RGB-D sequence (or the result failed its sanity checks)."""


# --------------------------------------------------------------------------------------------- ground truth
@dataclass
class Trajectory:
    """A TUM trajectory: camera-to-world poses with timestamps."""

    ts: np.ndarray  # (N,) seconds, strictly increasing
    t: np.ndarray   # (N, 3) camera positions
    q: np.ndarray   # (N, 4) unit quaternions, scalar last (x, y, z, w)

    def __len__(self) -> int:
        return len(self.ts)


def parse_groundtruth(text: str) -> Trajectory:
    """Parse ``timestamp tx ty tz qx qy qz qw`` lines (``#`` comments and malformed lines are skipped)."""
    rows = []
    for line in text.splitlines():
        parts = line.split()
        if not parts or parts[0].startswith("#") or len(parts) < 8:
            continue
        try:
            rows.append([float(v) for v in parts[:8]])
        except ValueError:
            continue
    a = np.asarray(rows, dtype=np.float64).reshape(-1, 8)
    a = a[np.all(np.isfinite(a), axis=1)]
    a = a[np.argsort(a[:, 0], kind="stable")]
    if len(a):
        a = a[np.concatenate([[True], np.diff(a[:, 0]) > 0])]  # drop duplicate timestamps
    if len(a) < 2:
        raise ConversionError("the ground-truth file has fewer than two poses")
    q = a[:, 4:8]
    norms = np.linalg.norm(q, axis=1)
    if np.any(norms < 1e-6):
        raise ConversionError("the ground-truth file has invalid quaternions")
    return Trajectory(ts=a[:, 0].copy(), t=a[:, 1:4].copy(), q=q / norms[:, None])


def load_groundtruth(path: str | Path) -> Trajectory:
    return parse_groundtruth(Path(path).read_text(encoding="utf-8", errors="replace"))


def interpolate_poses(traj: Trajectory, ts: Sequence[float] | np.ndarray,
                      max_gap: float = GT_MAX_GAP) -> tuple[np.ndarray, np.ndarray]:
    """Camera-to-world 4x4 poses at ``ts`` (slerp for rotation, linear for position) and a boolean mask of the
    queries the ground truth covers: inside its time span and not across a gap longer than ``max_gap``.
    Uncovered entries are NaN."""
    from scipy.spatial.transform import Rotation, Slerp

    q_ts = np.atleast_1d(np.asarray(ts, dtype=np.float64))
    T = np.full((len(q_ts), 4, 4), np.nan)
    j = np.searchsorted(traj.ts, q_ts, side="right")
    lo = np.clip(j - 1, 0, len(traj) - 2)
    hi = lo + 1
    on_sample = (np.abs(traj.ts[lo] - q_ts) < 1e-6) | (np.abs(traj.ts[hi] - q_ts) < 1e-6)
    short_gap = (traj.ts[hi] - traj.ts[lo]) <= max_gap + 1e-9
    valid = (q_ts >= traj.ts[0]) & (q_ts <= traj.ts[-1]) & (short_gap | on_sample)
    if valid.any():
        sel = q_ts[valid]
        rot = Slerp(traj.ts, Rotation.from_quat(traj.q))(sel).as_matrix()
        pos = np.stack([np.interp(sel, traj.ts, traj.t[:, k]) for k in range(3)], axis=1)
        out = np.repeat(np.eye(4)[None], len(sel), axis=0)
        out[:, :3, :3], out[:, :3, 3] = rot, pos
        T[valid] = out
    return T, valid


def ate(est_positions: np.ndarray, gt_positions: np.ndarray, with_scale: bool = True) -> dict[str, Any]:
    """Absolute trajectory error after a Sim(3) (or SE(3)) Umeyama alignment of estimated onto true positions.

    ``scale_error_pct`` is how much larger the estimate is than the truth (+5 = 5 % too big); the transform maps
    estimated positions onto the ground truth."""
    est = np.asarray(est_positions, dtype=np.float64)
    gt = np.asarray(gt_positions, dtype=np.float64)
    if est.ndim != 2 or est.shape[1] != 3 or est.shape != gt.shape:
        raise ValueError("expected two (N, 3) arrays of matching shape")
    s, R, t, rms = umeyama(est, gt, with_scale=with_scale)
    err = np.linalg.norm(s * est @ R.T + t - gt, axis=1)
    T = np.eye(4)
    T[:3, :3], T[:3, 3] = s * R, t
    return {
        "ate_rmse_m": round(rms, 4),
        "ate_median_m": round(float(np.median(err)), 4),
        "ate_mean_m": round(float(err.mean()), 4),
        "ate_max_m": round(float(err.max()), 4),
        "scale": round(s, 5),
        "scale_error_pct": round((1.0 / s - 1.0) * 100.0, 2) if s > 0 else None,
        "frames": int(len(est)),
        "transform": T.round(6).tolist(),
    }


def trajectory_error(est_ts: Sequence[float], est_positions: np.ndarray, gt: Trajectory, *,
                     with_scale: bool = True, max_gap: float = GT_MAX_GAP) -> dict[str, Any]:
    """ATE of estimated camera positions taken at ``est_ts`` against a ground-truth trajectory (interpolated to
    those timestamps). Cameras outside the ground truth are left out; ``frames_total`` counts all of them."""
    T, valid = interpolate_poses(gt, est_ts, max_gap)
    if int(valid.sum()) < 3:
        raise ValueError("fewer than 3 estimated cameras overlap the ground truth")
    out = ate(np.asarray(est_positions, dtype=np.float64)[valid], T[valid, :3, 3], with_scale=with_scale)
    out["frames_total"] = len(T)
    return out


def fr1_room_rgb_timestamps() -> list[float]:
    """Timestamps of the 1362 colour frames of fr1_room, in the frame order of ``…-rgb.avi`` (verified frame by
    frame against the PNGs), so plain-video and photo samples cut from the .avi can be scored against ground truth."""
    return read_timestamps(TIMESTAMPS_FR1_ROOM)


def read_timestamps(path: str | Path) -> list[float]:
    """Timestamps from a TUM index file (``rgb.txt``) or a plain one-per-line list."""
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if parts and not parts[0].startswith("#"):
            out.append(float(parts[0]))
    return out


def detect_up_axis(rotations: np.ndarray) -> tuple[str, np.ndarray]:
    """World up axis of a hand-held sequence: the camera's image-down axis (+y) points towards the floor on
    average. Returns the signed world axis (``"+z"``…) and the mean camera-down direction."""
    down = np.asarray(rotations, dtype=np.float64)[:, :, 1].mean(axis=0)
    n = float(np.linalg.norm(down))
    if n < 0.3:
        raise ConversionError("cannot tell which way is up: the camera orientation varies too much")
    down /= n
    k = int(np.argmax(np.abs(down)))
    if abs(down[k]) < 0.6:
        raise ConversionError(f"cannot tell which way is up: mean camera-down axis {down.round(2).tolist()}")
    return ("+" if down[k] < 0 else "-") + "xyz"[k], down


def up_rotation(axis: str) -> np.ndarray:
    """Rotation taking the signed world axis ``axis`` to the AR world's +y (for ``"+z"``: inv(Y_UP_TO_Z_UP))."""
    if axis not in _AXES:
        raise ValueError(f"world_up must be one of {sorted(_AXES)} or 'auto'")
    return rotation_between(np.array(_AXES[axis]), np.array([0.0, 1.0, 0.0]))


# --------------------------------------------------------------------------------------------- sources
def _imread(path: Path, flags: int) -> np.ndarray | None:
    import cv2

    try:
        return cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), flags)  # unicode-safe on Windows
    except (OSError, ValueError):
        return None


def _sharpness(gray: np.ndarray) -> float:
    """Variance of the Laplacian, as the pipeline's keyframe selection measures it."""
    import cv2

    return float(cv2.Laplacian(gray, cv2.CV_32F).var())


def _stamp(name: str) -> float | None:
    p = PurePosixPath(name)
    if p.suffix.lower() != ".png":
        return None
    try:
        return float(p.stem)
    except ValueError:
        return None


class _CountingReader:
    """File wrapper that counts bytes read, for progress while streaming a compressed archive."""

    def __init__(self, f) -> None:
        self.f, self.pos = f, 0

    def read(self, n: int = -1) -> bytes:
        b = self.f.read(n)
        self.pos += len(b)
        return b


class TumSequence:
    """Uniform access to an extracted TUM sequence folder or its archive (.tgz / .tar.gz / .tar).

    Archives are streamed: every :meth:`iter` pass decompresses the archive once, and nothing but the requested
    members is read into memory. Small index files (``groundtruth.txt``, ``rgb.txt``, ``depth.txt``) seen during a
    pass are kept for :meth:`text`.
    """

    TEXTS = ("groundtruth.txt", "rgb.txt", "depth.txt")

    def __init__(self, src: str | Path) -> None:
        self.path = resolve_sequence(Path(src))
        self.is_archive = self.path.is_file()
        self.name = self.path.name.split(".")[0] if self.is_archive else self.path.name
        self._texts: dict[str, str] = {}

    def iter(self, folder: str, progress: Callable[[float], None] | None = None
             ) -> Iterator[tuple[float, Callable[[], bytes], Path | None]]:
        """Yield ``(timestamp, read, local_path)`` for every ``<folder>/<timestamp>.png``. ``read()`` returns the
        file bytes and must be called before advancing; ``local_path`` is set for folders (None for archives)."""
        if not self.is_archive:
            entries = sorted((ts, p) for p in (self.path / folder).glob("*.png") if (ts := _stamp(p.name)) is not None)
            for k, (ts, p) in enumerate(entries):
                yield ts, p.read_bytes, p
                if progress and k % 50 == 0:
                    progress(k / max(len(entries), 1))
            return
        size = max(self.path.stat().st_size, 1)
        with open(self.path, "rb") as raw:
            counter = _CountingReader(raw)
            with tarfile.open(fileobj=counter, mode="r|*") as tf:  # type: ignore[call-overload]
                for k, m in enumerate(tf):
                    if not m.isfile():
                        continue
                    parts = PurePosixPath(m.name).parts
                    if parts and parts[-1] in self.TEXTS and m.size < 20_000_000:
                        f = tf.extractfile(m)
                        if f is not None:
                            self._texts[parts[-1]] = f.read().decode("utf-8", errors="replace")
                        continue
                    if len(parts) < 2 or parts[-2] != folder or (ts := _stamp(parts[-1])) is None:
                        continue

                    def read(m=m) -> bytes:
                        f = tf.extractfile(m)
                        if f is None:
                            raise ConversionError(f"cannot read {m.name} from the archive")
                        return f.read()

                    yield ts, read, None
                    if progress and k % 50 == 0:
                        progress(counter.pos / size)

    def text(self, name: str) -> str | None:
        if name not in self._texts and not self.is_archive and (self.path / name).is_file():
            self._texts[name] = (self.path / name).read_text(encoding="utf-8", errors="replace")
        return self._texts.get(name)


def resolve_sequence(src: Path) -> Path:
    """The sequence folder (the one holding ``rgb/``) or archive behind ``src``: the folder itself, a parent with
    exactly one sequence folder in it, an archive, or a folder holding exactly one archive."""
    if src.is_file():
        if src.name.endswith((".tgz", ".tar.gz", ".tar")):
            return src
        raise ConversionError(f"{src.name} is not a TUM sequence archive (.tgz)")
    if not src.is_dir():
        raise ConversionError(f"{src} does not exist")
    if (src / "rgb").is_dir():
        return src
    folders = [d for d in src.iterdir() if d.is_dir() and (d / "rgb").is_dir()]
    if len(folders) == 1:
        return folders[0]
    archives = [f for f in src.iterdir() if f.is_file() and f.name.endswith((".tgz", ".tar.gz"))]
    if not folders and len(archives) == 1:
        return archives[0]
    raise ConversionError(f"{src} holds no single TUM sequence (a folder with rgb/ and depth/, or its .tgz)")


def _spill(folder: Path, key: int, data: bytes) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / f"{key}.png"
    p.write_bytes(data)
    return p


def _png(img: np.ndarray) -> bytes:
    import cv2

    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise ConversionError("PNG encoding failed")
    return buf.tobytes()


def depth_to_mm(raw: np.ndarray, units_per_m: float = DEPTH_UNITS_PER_M) -> tuple[np.ndarray, np.ndarray]:
    """TUM depth (uint16, ``units_per_m``) -> uint16 millimetres and a 0/1/2 confidence map by range."""
    mm = np.round(raw.astype(np.float64) * (1000.0 / units_per_m)).clip(0, 65535).astype(np.uint16)
    conf = np.zeros(mm.shape, np.uint8)
    conf[(mm > 0) & (mm <= CONF_FAIR_M * 1000)] = 1
    conf[(mm > 0) & (mm <= CONF_GOOD_M * 1000)] = 2
    return mm, conf


# --------------------------------------------------------------------------------------------- RGB-D -> bundle
def convert_tum_rgbd(src: str | Path, out_dir: str | Path, fps: float = 10.0, max_frames: int | None = None, *,
                     groundtruth: str | Path | None = None, intrinsics: Sequence[float] = ROS_DEFAULT_K,
                     depth_every: int = 1, depth_units_per_m: float = DEPTH_UNITS_PER_M, world_up: str = "auto",
                     progress: Progress | None = None) -> dict[str, Any]:
    """Convert a TUM RGB-D sequence (extracted folder or .tgz) into a capture bundle in ``out_dir``.

    Writes ``video.mp4``, ``frames.jsonl``, ``depth.zip`` and ``manifest.json`` (the four files a ``phone_capture``
    scan uploads) plus ``conversion.json`` with the report this returns. ``max_frames`` keeps only the first frames
    (quick previews and tests); ``groundtruth`` overrides the sequence's own ``groundtruth.txt``. Raises
    :class:`ConversionError` when the input is unusable or the up axis / depth scale look wrong.
    """
    import cv2

    if fps <= 0 or depth_every < 1:
        raise ValueError("fps must be positive and depth_every >= 1")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    report: Progress = progress or (lambda p, m: None)
    seq = TumSequence(src)
    fx, fy, cx, cy = (float(v) for v in intrinsics)
    with tempfile.TemporaryDirectory(prefix="tum-", dir=out) as tmp_dir:
        tmp = Path(tmp_dir)

        # 1) colour: keep the sharpest frame of every 1/fps time slot
        best: dict[int, tuple[float, float, Path]] = {}
        seen = 0
        for ts, read, local in seq.iter("rgb", lambda p: report(0.4 * p, "choosing sharp colour frames")):
            data = read()
            gray = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_REDUCED_GRAYSCALE_2)
            if gray is None:
                log.warning("skipping unreadable colour frame %.6f", ts)
                continue
            seen += 1
            s = _sharpness(gray)
            slot = int(math.floor(ts * fps + 1e-6))
            if slot not in best or s > best[slot][0]:
                best[slot] = (s, ts, local or _spill(tmp / "rgb", slot, data))
        frames = sorted(best.values(), key=lambda b: b[1])
        if max_frames:
            frames = frames[:max_frames]
        if len(frames) < 2:
            raise ConversionError("the sequence has fewer than two readable colour frames")
        rgb_ts = np.array([f[1] for f in frames])

        # 2) ground-truth poses, rotated into the y-up AR world
        # (an archive may list groundtruth.txt after the colour frames: then it is picked up during the depth pass)
        gt_text = (Path(groundtruth).read_text(encoding="utf-8", errors="replace") if groundtruth
                   else seq.text("groundtruth.txt"))
        T_tum, has_pose = (None, None) if gt_text is None else interpolate_poses(parse_groundtruth(gt_text), rgb_ts)

        # 3) depth: nearest depth frame within 20 ms of each kept colour frame (every depth_every-th frame)
        depth_for: dict[int, tuple[float, Path]] = {}
        for ts, read, local in seq.iter("depth", lambda p: report(0.4 + 0.2 * p, "matching depth frames")):
            k = int(np.clip(np.searchsorted(rgb_ts, ts), 1, len(rgb_ts) - 1))
            k = k - 1 if abs(rgb_ts[k - 1] - ts) <= abs(rgb_ts[k] - ts) else k
            dt = abs(float(rgb_ts[k]) - ts)
            if dt <= ASSOC_MAX_DT and k % depth_every == 0 and (k not in depth_for or dt < depth_for[k][0]):
                depth_for[k] = (dt, local or _spill(tmp / "depth", k, read()))
        if T_tum is None:
            gt_text = seq.text("groundtruth.txt")
            if gt_text is None:
                raise ConversionError("the sequence has no groundtruth.txt (camera poses)")
            T_tum, has_pose = interpolate_poses(parse_groundtruth(gt_text), rgb_ts)
        assert has_pose is not None
        if int(has_pose.sum()) < 10:
            raise ConversionError(f"only {int(has_pose.sum())} frames are covered by the ground truth")
        up_axis, down_tum = (detect_up_axis(T_tum[has_pose, :3, :3]) if world_up == "auto"
                             else (world_up, np.full(3, np.nan)))
        A = np.eye(4)
        A[:3, :3] = up_rotation(up_axis)

        # 4) write the bundle
        report(0.6, "writing the capture bundle")
        video_path = out / "video.mp4"
        vw = None
        size = (0, 0)
        lines: list[str] = []
        n_depth = 0
        cam_y: list[float] = []
        cam_down: list[np.ndarray] = []
        floor_samples: list[np.ndarray] = []
        sample_every = max(1, len(frames) // 24)
        ts0 = float(rgb_ts[0])
        with zipfile.ZipFile(out / "depth.zip", "w", zipfile.ZIP_STORED) as dz:
            for i, (_, ts, path) in enumerate(frames):
                color = _imread(path, cv2.IMREAD_COLOR)
                if color is None:
                    raise ConversionError(f"unreadable colour frame at {ts:.6f}")
                h, w = color.shape[:2]
                if vw is None:
                    size = (w, h)
                    vw = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"mp4v"), fps, size)
                    if not vw.isOpened():
                        raise ConversionError("OpenCV cannot write MPEG-4 video on this machine")
                elif (w, h) != size:
                    raise ConversionError(f"colour frame at {ts:.6f} is {w}x{h}, expected {size[0]}x{size[1]}")
                vw.write(color)
                rec: dict[str, Any] = {"i": i, "t": round(float(ts) - ts0, 6), "ts": float(ts),
                                       "intrinsics": [fx, fy, cx, cy], "image_size": [w, h]}
                if has_pose[i]:
                    T = A @ T_tum[i]
                    rec["pose"] = [round(v, 7) for v in T.flatten(order="F").tolist()]
                    rec["tracking"] = "normal"
                    cam_y.append(float(T[1, 3]))
                    cam_down.append(T[:3, 1])
                else:
                    T = None
                    rec["pose"] = np.eye(4).flatten(order="F").tolist()
                    rec["tracking"], rec["tracking_reason"] = "not_available", "no motion-capture pose"
                dep = depth_for.get(i)
                raw = _imread(dep[1], cv2.IMREAD_UNCHANGED) if dep else None
                if raw is not None and raw.dtype == np.uint16 and raw.shape == (h, w):
                    mm, conf = depth_to_mm(raw, depth_units_per_m)
                    dz.writestr(f"depth/{i:06d}.png", _png(mm))
                    dz.writestr(f"depth/{i:06d}_conf.png", _png(conf))
                    rec["depth"], rec["depth_conf"] = f"depth/{i:06d}.png", f"depth/{i:06d}_conf.png"
                    n_depth += 1
                    if T is not None and i % sample_every == 0:
                        floor_samples.append(_world_points(mm, conf, (fx, fy, cx, cy), T)[:, 1])
                elif dep is not None:
                    log.warning("skipping depth frame for %.6f (not a %dx%d uint16 PNG)", ts, w, h)
                lines.append(json.dumps(rec, separators=(",", ":")))
                if i % 25 == 0:
                    report(0.6 + 0.35 * i / len(frames), f"wrote {i} of {len(frames)} frames")
        assert vw is not None
        vw.release()
    (out / "frames.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 5) sanity checks in the output (AR) frame: cameras look down on average and sit 0.3-2.5 m above the floor
    report(0.97, "checking the up axis and depth scale")
    down_ar = np.mean(cam_down, axis=0)
    down_ar /= max(float(np.linalg.norm(down_ar)), 1e-9)
    check: dict[str, Any] = {"camera_down_mean": down_ar.round(3).tolist(), "floor_y_m": None, "camera_height_m": None}
    if floor_samples:
        y = np.concatenate(floor_samples)
        floor_y = float(np.percentile(y, 1.0))
        heights = np.asarray(cam_y) - floor_y
        check.update(floor_y_m=round(floor_y, 3), camera_height_m={
            "median": round(float(np.median(heights)), 3), "min": round(float(heights.min()), 3),
            "max": round(float(heights.max()), 3)})
    problems = []
    if down_ar[1] > -0.5:
        problems.append(f"cameras do not look down on average (mean camera-down {check['camera_down_mean']})")
    if check["camera_height_m"] and not 0.3 <= check["camera_height_m"]["median"] <= 2.5:
        problems.append(f"median camera height {check['camera_height_m']['median']} m above the floor is implausible")

    duration = float(rgb_ts[-1] - rgb_ts[0]) + 1.0 / fps
    manifest = {
        "format": "sdt-capture", "version": 1, "platform": "tum-rgbd", "app_version": "sdt-tum-converter-1",
        "device": {"model": "Microsoft Kinect (TUM RGB-D benchmark)", "os": "n/a", "has_lidar": False,
                   "has_depth_api": True},
        "duration_s": round(duration, 3),
        "video": {"file": "video.mp4", "width": size[0], "height": size[1], "fps": fps, "codec": "mp4v"},
        "pose_convention": "opencv", "pose_layout": "column_major_4x4", "world_up": "+y",
        "depth": {"available": n_depth > 0, "width": size[0], "height": size[1], "units": "mm",
                  "source": "structured_light", "every_nth_frame": depth_every},
        "scale_reference": None,
        "source": {"dataset": "TUM RGB-D", "sequence": seq.name, "license": "CC-BY-4.0", "url": TUM_DATASET_URL,
                   "intrinsics": "ROS default, not undistorted", "world_up": up_axis},
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    result = {
        "sequence": seq.name, "source": str(seq.path), "source_colour_frames": seen, "frames": len(frames),
        "fps": fps, "duration_s": round(duration, 3), "with_pose": int(has_pose.sum()), "with_depth": n_depth,
        "depth_max_dt_s": round(max((d[0] for d in depth_for.values()), default=0.0), 4),
        "intrinsics": [fx, fy, cx, cy], "undistorted": False, "world_up_source": up_axis,
        "camera_down_source_mean": np.asarray(down_tum).round(3).tolist(), **check,
        "files": {n: (out / n).stat().st_size for n in BUNDLE_FILES},
    }
    (out / "conversion.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    if problems:
        raise ConversionError("; ".join(problems))
    report(1.0, f"capture bundle ready: {len(frames)} frames, {n_depth} with depth")
    return result


def _world_points(mm: np.ndarray, conf: np.ndarray, K: Sequence[float], T_wc: np.ndarray,
                  step: int = 8) -> np.ndarray:
    """Every ``step``-th pixel with confident depth, back-projected into world coordinates."""
    fx, fy, cx, cy = K
    vs, us = np.mgrid[0:mm.shape[0]:step, 0:mm.shape[1]:step]
    z = mm[vs, us].astype(np.float64) / 1000.0
    ok = (conf[vs, us] >= 1) & (z > 0.15)
    z, us, vs = z[ok], us[ok], vs[ok]
    pc = np.stack([(us - cx) / fx * z, (vs - cy) / fy * z, z], axis=1)
    return pc @ T_wc[:3, :3].T + T_wc[:3, 3]


def verify_bundle(folder: str | Path) -> dict[str, Any]:
    """Load a converted bundle with the pipeline's own reader and measure what the pipeline will see: pose and depth
    availability, and camera heights above the floor along +y from the depth maps (the up-axis check)."""
    from ..pipeline.bundle import load_bundle

    folder = Path(folder)
    files = {n: folder / n for n in BUNDLE_FILES if (folder / n).is_file()}
    manifest = json.loads(files["manifest.json"].read_text(encoding="utf-8")) if "manifest.json" in files else None
    bundle = load_bundle(files, manifest)
    try:
        normal = [f for f in bundle.frames if f.tracking == "normal"]
        out: dict[str, Any] = {
            "has_poses": bundle.has_poses, "has_depth": bundle.has_depth, "depth_source": bundle.depth_source,
            "frames": len(bundle.frames), "tracked": len(normal), "with_depth": sum(1 for f in bundle.frames if f.depth),
            "video_size": list(bundle.video_size), "video_fps": bundle.fps, "video_frames": bundle.frame_count,
        }
        ys, cams = [], []
        for fm in normal[:: max(1, len(normal) // 24)]:
            d = bundle.read_depth(fm)
            if d is None:
                continue
            depth, conf = d
            mm = np.nan_to_num(depth * 1000.0).astype(np.uint16)
            c = conf if conf is not None else np.full(mm.shape, 2, np.uint8)
            Kd = fm.K.copy()
            Kd[0] *= mm.shape[1] / bundle.video_size[0]
            Kd[1] *= mm.shape[0] / bundle.video_size[1]
            ys.append(_world_points(mm, c, (Kd[0, 0], Kd[1, 1], Kd[0, 2], Kd[1, 2]), fm.T_wc)[:, 1])
            cams.append(float(fm.T_wc[1, 3]))
        if ys:
            floor_y = float(np.percentile(np.concatenate(ys), 1.0))
            h = np.asarray(cams) - floor_y
            out["floor_y_m"] = round(floor_y, 3)
            out["camera_height_m"] = {"median": round(float(np.median(h)), 3), "min": round(float(h.min()), 3),
                                      "max": round(float(h.max()), 3)}
        if normal:
            down = np.mean([f.T_wc[:3, 1] for f in normal], axis=0)
            out["camera_down_mean"] = (down / np.linalg.norm(down)).round(3).tolist()
        return out
    finally:
        bundle.close()


# --------------------------------------------------------------------------------------------- video + photos
def _nominal_fps(measured: float) -> float:
    """Snap a measured frame rate (TUM's Kinect: 31.2 Hz median) to the nearest standard rate within 8 %."""
    for rate in (15.0, 24.0, 25.0, 30.0, 50.0, 60.0):
        if abs(measured - rate) <= 0.08 * rate:
            return rate
    return float(round(measured, 2))


def _frame_source(src: Path, timestamps: Sequence[float] | str | Path | None
                  ) -> tuple[Callable[[], Iterator[np.ndarray]], float, list[float] | None, int]:
    """A re-iterable BGR frame source for a video file or a TUM (rgb) folder, its fps, timestamps and frame count."""
    import cv2

    if src.is_dir():
        rgb_dir = src / "rgb" if (src / "rgb").is_dir() else src
        entries = sorted((ts, p) for p in rgb_dir.glob("*.png") if (ts := _stamp(p.name)) is not None)
        if not entries:
            raise ConversionError(f"{rgb_dir} holds no <timestamp>.png colour frames")
        stamps = [ts for ts, _ in entries]
        fps = _nominal_fps(1.0 / float(np.median(np.diff(stamps)))) if len(stamps) > 1 else 30.0

        def frames() -> Iterator[np.ndarray]:
            for _, p in entries:
                img = _imread(p, cv2.IMREAD_COLOR)
                if img is None:
                    raise ConversionError(f"unreadable colour frame {p.name}")
                yield img

        return frames, float(fps), stamps, len(entries)

    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise ConversionError(f"{src.name} cannot be decoded")
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0) or 30.0
    count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    cap.release()

    def frames() -> Iterator[np.ndarray]:
        c = cv2.VideoCapture(str(src))
        try:
            while True:
                ok, img = c.read()
                if not ok:
                    return
                yield img
        finally:
            c.release()

    stamps = None
    if timestamps is not None:
        stamps = (read_timestamps(timestamps) if isinstance(timestamps, (str, Path)) else
                  [float(t) for t in timestamps])
    return frames, fps, stamps, count


def _stretches(motion: np.ndarray, count: int, n: int) -> list[np.ndarray]:
    """Frame indices of ``n`` equal stretches of accumulated camera motion (their middle 70 %)."""
    cum = np.concatenate([[0.0], np.cumsum(np.asarray(motion, dtype=np.float64)[1:count])])
    if cum[-1] <= 1e-9:  # no measurable motion: spread evenly in time
        cum = np.arange(count, dtype=np.float64)
    edges = np.linspace(0.0, cum[-1], n + 1)
    out = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        pad = 0.15 * (hi - lo)
        cand = np.flatnonzero((cum >= lo + pad) & (cum <= hi - pad))
        if cand.size == 0:
            cand = np.flatnonzero((cum >= lo) & (cum <= hi))
        if cand.size == 0:
            cand = np.array([int(np.argmin(np.abs(cum - (lo + hi) / 2)))])
        out.append(cand)
    return out


def photo_candidates(sharpness: np.ndarray, motion: np.ndarray, n: int, per_stretch: int = 4) -> set[int]:
    """The frames :func:`pick_photos` may choose from: the ``per_stretch`` sharpest of every stretch."""
    sharpness = np.asarray(sharpness, dtype=np.float64)
    if n >= len(sharpness):
        return set(range(len(sharpness)))
    return {int(j) for c in _stretches(motion, len(sharpness), n) for j in c[np.argsort(-sharpness[c])][:per_stretch]}


def pick_photos(sharpness: np.ndarray, motion: np.ndarray, n: int, avoid: np.ndarray | None = None,
                per_stretch: int = 4) -> list[int]:
    """``n`` frame indices spread evenly along the accumulated camera motion (``motion[i]`` = image motion from
    frame i-1 to i), each the sharpest frame in the middle 70 % of its stretch. With ``avoid`` (a boolean per
    frame, e.g. "a person is visible"), the sharpest of the ``per_stretch`` best frames that is not avoided wins."""
    sharpness = np.asarray(sharpness, dtype=np.float64)
    count = len(sharpness)
    if n >= count:
        return list(range(count))
    picks: list[int] = []
    for cand in _stretches(motion, count, n):
        ranked = cand[np.argsort(-sharpness[cand])]
        if avoid is not None:
            clean = [int(j) for j in ranked[:per_stretch] if not avoid[j]]
            if clean:
                picks.append(clean[0])
                continue
        picks.append(int(ranked[0]))
    picks = sorted(set(picks))
    if len(picks) < n:  # a single large jump covered several stretches: top up with the sharpest frames left
        taken = np.zeros(count, bool)
        for p in picks:
            taken[max(0, p - 2):p + 3] = True
        for j in np.argsort(-sharpness):
            if len(picks) >= n:
                break
            if not taken[j]:
                picks.append(int(j))
                taken[max(0, j - 2):j + 3] = True
        picks.sort()
    return picks


def _photo_exif(f35: int, ts: float | None, description: str, model: str):
    from PIL import Image

    exif = Image.Exif()
    exif[0x010F] = "Microsoft"                       # Make
    exif[0x0110] = model                             # Model
    exif[0x0131] = "Spatial Digital Twin sample converter"  # Software
    exif[0x010E] = description                       # ImageDescription
    exif[0x8298] = TUM_COPYRIGHT                     # Copyright
    sub = exif.get_ifd(0x8769)                       # Exif sub-IFD
    sub[0xA405] = int(f35)                           # FocalLengthIn35mmFilm
    if ts is not None:
        when = datetime.fromtimestamp(ts, tz=timezone.utc)
        sub[0x9003] = when.strftime("%Y:%m:%d %H:%M:%S")  # DateTimeOriginal (UTC)
        sub[0x9291] = f"{when.microsecond // 1000:03d}"   # SubSecTimeOriginal
        sub[0x9011] = "+00:00"                             # OffsetTimeOriginal
    return exif


def blur_heads(bgr: np.ndarray, boxes: Sequence[Sequence[float]]) -> np.ndarray:
    """Blur the head region (top 30 % of each ``[x1, y1, x2, y2]`` person box, widened a little) beyond
    recognition; used when a sample photo cannot avoid showing a person."""
    import cv2

    out = bgr.copy()
    H, W = out.shape[:2]
    for x1, y1, x2, y2 in boxes:
        bw, bh = x2 - x1, y2 - y1
        hx1, hx2 = int(max(0, x1 - 0.1 * bw)), int(min(W, x2 + 0.1 * bw))
        hy1, hy2 = int(max(0, y1 - 0.05 * bh)), int(min(H, y1 + 0.3 * bh))
        if hx2 - hx1 < 2 or hy2 - hy1 < 2:
            continue
        roi = out[hy1:hy2, hx1:hx2]
        small = cv2.resize(roi, (max(1, roi.shape[1] // 12), max(1, roi.shape[0] // 12)), interpolation=cv2.INTER_AREA)
        coarse = cv2.resize(small, (roi.shape[1], roi.shape[0]), interpolation=cv2.INTER_LINEAR)
        out[hy1:hy2, hx1:hx2] = cv2.GaussianBlur(coarse, (0, 0), sigmaX=max(3.0, roi.shape[1] / 10))
    return out


def _person_detector():
    """The installed person detector, or None (optional: only used to keep people out of sample photos)."""
    try:
        from ..vision.person_detector import get_person_detector

        return get_person_detector()
    except Exception:  # noqa: BLE001 - optional model; any load problem just disables the preference
        log.info("no person detector: sample photos may show people")
        return None


def extract_video_and_photos(src: str | Path, out_dir: str | Path, n_photos: int = 36, *,
                             timestamps: Sequence[float] | str | Path | None = None,
                             intrinsics: Sequence[float] = ROS_DEFAULT_K, write_video: bool = True,
                             jpeg_quality: int = 92, camera_model: str = "Kinect (TUM RGB-D benchmark)",
                             avoid_people: bool = True, progress: Progress | None = None) -> dict[str, Any]:
    """Turn a walkthrough (a video such as ``…-rgb.avi``, or a TUM folder of colour PNGs) into the plain-video and
    photo-set samples.

    Writes ``video.mp4`` (every source frame at the source rate, mp4v) and ``photos/photo_0001.jpg``… — ``n_photos``
    sharp frames spread evenly along the camera motion (accumulated optical flow), each the sharpest of its stretch;
    with ``avoid_people`` and an installed person detector, frames showing people are skipped when a sharp
    alternative exists in the same stretch. Photos carry EXIF ``FocalLengthIn35mmFilm`` (from ``intrinsics``; the
    diagonal convention f_px = f35 * diag / 43.27, rounded to whole millimetres as EXIF requires) so the photo
    pipeline uses the real focal length, and the capture time when known. ``timestamps`` (a list, or an ``rgb.txt``)
    gives each video frame's time for ground-truth checks; TUM folders carry their own. Also writes
    ``extract.json`` with what this returns.
    """
    import cv2
    from PIL import Image

    src, out = Path(src), Path(out_dir)
    if not src.exists():
        raise ConversionError(f"{src} does not exist")
    report: Progress = progress or (lambda p, m: None)
    frames, fps, stamps, count = _frame_source(src, timestamps)
    out.mkdir(parents=True, exist_ok=True)

    # pass 1: re-encode the video and measure sharpness and image motion per frame
    sharp: list[float] = []
    motion: list[float] = []
    prev = None
    vw = None
    size = (0, 0)
    for i, img in enumerate(frames()):
        h, w = img.shape[:2]
        if write_video:
            if vw is None:
                size = (w, h)
                vw = cv2.VideoWriter(str(out / "video.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), fps, size)
                if not vw.isOpened():
                    raise ConversionError("OpenCV cannot write MPEG-4 video on this machine")
            if (w, h) != size:
                img = cv2.resize(img, size, interpolation=cv2.INTER_AREA)
            vw.write(img)
        size = size if write_video else (w, h)
        gray = cv2.cvtColor(cv2.resize(img, (320, max(1, round(320 * h / w))), interpolation=cv2.INTER_AREA),
                            cv2.COLOR_BGR2GRAY)
        sharp.append(_sharpness(gray))
        tiny = cv2.resize(gray, (160, max(1, round(160 * h / w))), interpolation=cv2.INTER_AREA)
        if prev is None:
            motion.append(0.0)
        else:
            flow = cv2.calcOpticalFlowFarneback(prev, tiny, None, 0.5, 2, 13, 2, 5, 1.1, 0)
            motion.append(float(np.median(np.linalg.norm(flow, axis=2))) / tiny.shape[1])
        prev = tiny
        if i % 50 == 0:
            report(0.8 * i / max(count, i + 1), f"analysed {i} frames")
    if vw is not None:
        vw.release()
    n = len(sharp)
    if n == 0:
        raise ConversionError(f"{src.name} has no decodable frames")
    if stamps is not None and len(stamps) != n:
        log.warning("ignoring %d timestamps for %d frames", len(stamps), n)
        stamps = None

    # pass 2 (optional): look for people in the candidate frames, so the photo set prefers empty views
    n_photos = max(1, n_photos)
    people: dict[int, list[list[float]]] = {}
    detector = _person_detector() if avoid_people else None
    if detector is not None:
        cands = photo_candidates(np.asarray(sharp), np.asarray(motion), n_photos)
        for i, img in enumerate(frames()):
            if i in cands:
                people[i] = [b.as_list() for b in detector.detect(img, conf=0.5)]
                if len(people) % 10 == 0:
                    report(0.8 + 0.1 * len(people) / len(cands), "looking for people in the candidate photos")
    avoid = np.array([bool(people.get(i)) for i in range(n)]) if people else None

    # pass 3: write the chosen frames as photos with EXIF
    picks = pick_photos(np.asarray(sharp), np.asarray(motion), n_photos, avoid=avoid)
    fx = float(intrinsics[0])
    f35 = max(1, round(fx * F35_DIAGONAL_MM / math.hypot(*size)))
    photo_dir = out / "photos"
    photo_dir.mkdir(exist_ok=True)
    med = float(np.median(sharp)) or 1.0
    photos: list[dict[str, Any]] = []
    want = {j: k for k, j in enumerate(picks)}
    for i, img in enumerate(frames()):
        if i not in want:
            continue
        name = f"photo_{want[i] + 1:04d}.jpg"
        ts = stamps[i] if stamps is not None else None
        boxes = people.get(i) or []
        if boxes:  # no people-free alternative in this stretch: make the person unrecognisable
            img = blur_heads(img, boxes)
        exif = _photo_exif(f35, ts, f"{src.name} frame {i}; pinhole fx={intrinsics[0]} fy={intrinsics[1]} "
                                    f"cx={intrinsics[2]} cy={intrinsics[3]} px", camera_model)
        Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)).save(photo_dir / name, "JPEG", quality=jpeg_quality,
                                                                   exif=exif)
        photos.append({"name": name, "frame": i, "ts": ts, "sharpness_rel": round(sharp[i] / med, 2),
                       "people": len(boxes) if detector is not None else None, "heads_blurred": bool(boxes)})
        report(0.9 + 0.1 * len(photos) / len(picks), f"wrote {len(photos)} of {len(picks)} photos")
    photos.sort(key=lambda p: p["name"])
    hfov = math.degrees(2 * math.atan(size[0] / 2 / fx))
    result = {
        "source": str(src), "frames": n, "fps": fps, "size": list(size),
        "video": {"file": "video.mp4", "codec": "mp4v", "fps": fps, "frames": n} if write_video else None,
        "photos": photos, "intrinsics": [float(v) for v in intrinsics], "f35_mm": f35, "hfov_deg": round(hfov, 2),
        "timestamps": "exact" if stamps is not None else "none",
        "people_check": detector.name if detector is not None else None,
        "frame_timestamps": stamps,
        "motion_total": round(float(np.sum(motion)), 3),
    }
    (out / "extract.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    return result


# --------------------------------------------------------------------------------------------- CLI
def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.samples.tum", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("convert", help="TUM RGB-D folder or .tgz -> capture bundle")
    c.add_argument("src", type=Path)
    c.add_argument("out", type=Path)
    c.add_argument("--fps", type=float, default=10.0)
    c.add_argument("--max-frames", type=int)
    c.add_argument("--groundtruth", type=Path)
    e = sub.add_parser("extract", help="video or TUM folder -> video.mp4 + photos")
    e.add_argument("src", type=Path)
    e.add_argument("out", type=Path)
    e.add_argument("--photos", type=int, default=36)
    e.add_argument("--timestamps", type=Path, help="rgb.txt with one timestamp per video frame")
    v = sub.add_parser("verify", help="load a converted bundle with the pipeline reader and check it")
    v.add_argument("folder", type=Path)
    args = ap.parse_args(argv)

    def show(p: float, msg: str) -> None:
        print(f"\r{p * 100:5.1f}%  {msg[:70]:<70}", end="", flush=True)

    if args.cmd == "convert":
        res = convert_tum_rgbd(args.src, args.out, args.fps, args.max_frames, groundtruth=args.groundtruth,
                               progress=show)
    elif args.cmd == "extract":
        res = extract_video_and_photos(args.src, args.out, args.photos, timestamps=args.timestamps, progress=show)
        res = {k: v for k, v in res.items() if k != "frame_timestamps"}
    else:
        res = verify_bundle(args.folder)
    print()
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
