"""Classical structure-from-motion fallback: COLMAP features + sequential matching, GLOMAP/COLMAP mapper.

Scale: aligned to device poses when the capture has them (Umeyama on camera centres), otherwise unknown and
estimated later from the camera-height prior, an ArUco marker or the reviewer's reference distance.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

import numpy as np

from ...config import get_settings
from ..bundle import PipelineError
from ..frames import Keyframe
from ..geometry3d import umeyama
from .base import Reconstruction, View

log = logging.getLogger("sdt.colmap")


def _run(cmd: list[str], cwd: Path, timeout: int = 3600) -> None:
    log.info("running %s", " ".join(cmd[:3]))
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise PipelineError(f"{Path(cmd[0]).name} {cmd[1]} failed: {r.stderr.strip()[-400:]}")


def _qvec2rot(q: np.ndarray) -> np.ndarray:
    w, x, y, z = q
    return np.array([
        [1 - 2 * y * y - 2 * z * z, 2 * x * y - 2 * w * z, 2 * z * x + 2 * w * y],
        [2 * x * y + 2 * w * z, 1 - 2 * x * x - 2 * z * z, 2 * y * z - 2 * w * x],
        [2 * z * x - 2 * w * y, 2 * y * z + 2 * w * x, 1 - 2 * x * x - 2 * y * y],
    ])


def parse_text_model(model: Path) -> tuple[dict[int, np.ndarray], dict[str, tuple[int, np.ndarray]], np.ndarray, np.ndarray]:
    cams: dict[int, np.ndarray] = {}
    for line in (model / "cameras.txt").read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        cid, mdl, w, h = int(parts[0]), parts[1], int(parts[2]), int(parts[3])
        p = [float(v) for v in parts[4:]]
        if mdl in ("SIMPLE_PINHOLE", "SIMPLE_RADIAL", "RADIAL"):
            f, cx, cy = p[0], p[1], p[2]
            fx = fy = f
        else:  # PINHOLE, OPENCV, …
            fx, fy, cx, cy = p[0], p[1], p[2], p[3]
        cams[cid] = np.array([[fx, 0, cx], [0, fy, cy], [0, 0, 1.0]])
    images: dict[str, tuple[int, np.ndarray]] = {}
    lines = [ln for ln in (model / "images.txt").read_text().splitlines() if ln and not ln.startswith("#")]
    for ln in lines[::2]:
        parts = ln.split()
        q = np.array([float(v) for v in parts[1:5]])
        t = np.array([float(v) for v in parts[5:8]])
        R = _qvec2rot(q)
        T_cw = np.eye(4)
        T_cw[:3, :3], T_cw[:3, 3] = R, t
        images[parts[9]] = (int(parts[8]), np.linalg.inv(T_cw))
    pts, cols = [], []
    for ln in (model / "points3D.txt").read_text().splitlines():
        if not ln or ln.startswith("#"):
            continue
        parts = ln.split()
        pts.append([float(v) for v in parts[1:4]])
        cols.append([int(parts[6]), int(parts[5]), int(parts[4])])  # BGR
    return cams, images, np.array(pts).reshape(-1, 3), np.array(cols, np.uint8).reshape(-1, 3)


def reconstruct_colmap(keyframes: list[Keyframe], workdir: Path, progress=None) -> Reconstruction:
    s = get_settings()
    colmap = shutil.which(s.colmap_bin)
    if colmap is None:
        raise PipelineError("COLMAP is not installed")
    glomap = shutil.which(s.glomap_bin)
    root = workdir / "colmap"
    img_dir = root / "images"
    shutil.rmtree(root, ignore_errors=True)
    img_dir.mkdir(parents=True)
    for kf in keyframes:
        shutil.copyfile(kf.path, img_dir / kf.path.name)
    db = root / "db.db"
    sparse = root / "sparse"
    sparse.mkdir()
    _run([colmap, "feature_extractor", "--database_path", str(db), "--image_path", str(img_dir),
          "--ImageReader.single_camera", "1", "--ImageReader.camera_model", "SIMPLE_RADIAL"], root)
    if progress:
        progress(0.3, "matching")
    _run([colmap, "sequential_matcher", "--database_path", str(db), "--SequentialMatching.overlap", "12"], root)
    if progress:
        progress(0.55, "mapping")
    if glomap:
        _run([glomap, "mapper", "--database_path", str(db), "--image_path", str(img_dir), "--output_path", str(sparse)],
             root)
    else:
        _run([colmap, "mapper", "--database_path", str(db), "--image_path", str(img_dir), "--output_path", str(sparse)],
             root)
    models = sorted(p for p in sparse.iterdir() if p.is_dir())
    if not models:
        raise PipelineError("structure-from-motion did not converge", "Walk slower with more overlap between views.")
    txt = root / "txt"
    txt.mkdir()
    _run([colmap, "model_converter", "--input_path", str(models[0]), "--output_path", str(txt), "--output_type", "TXT"],
         root)
    cams, images, pts, cols = parse_text_model(txt)
    by_name = {kf.path.name: kf for kf in keyframes}
    views = []
    for name, (cid, T_wc) in images.items():
        kf = by_name.get(name)
        if kf is not None:
            views.append(View(kf=kf, K=cams[cid], T_wc=T_wc))
    if len(views) < max(5, len(keyframes) // 3):
        raise PipelineError(f"only {len(views)} of {len(keyframes)} frames were registered")
    world, metric, scale_source = "arbitrary", False, "unknown"
    ar = [v for v in views if v.kf.T_wc is not None]
    diag = {"registered": len(views), "points": len(pts), "mapper": "glomap" if glomap else "colmap"}
    if len(ar) >= 5:
        sc, R, t, rms = umeyama(np.array([v.T_wc[:3, 3] for v in ar]), np.array([v.kf.T_wc[:3, 3] for v in ar]))
        S = np.eye(4)
        S[:3, :3], S[:3, 3] = sc * R, t
        for v in views:
            T = S @ v.T_wc
            T[:3, :3] /= sc
            v.T_wc = T
        pts = pts @ (sc * R).T + t
        world, metric, scale_source = "ar", True, "device_poses"
        diag["ar_alignment_rms_m"] = rms
    return Reconstruction(views=views, method="colmap", world=world, metric=metric, scale_source=scale_source,
                          sparse_points=pts, sparse_colors=cols, diagnostics=diag)
