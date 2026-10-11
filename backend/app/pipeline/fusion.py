"""Fusing per-view depth into a clean point cloud and a TSDF mesh (Open3D-free)."""
from __future__ import annotations

import logging

import numpy as np

from .geometry3d import backproject, radius_outlier_mask, transform, voxel_downsample
from .reconstruction.base import Reconstruction

log = logging.getLogger("sdt.fusion")


def fuse_points(rec: Reconstruction, voxel: float = 0.02, step: int = 2, max_points: int = 6_000_000) -> tuple[
        np.ndarray, np.ndarray, np.ndarray]:
    """Merged coloured cloud in the reconstruction frame. Returns (points, colours BGR, view-support count)."""
    if not rec.dense:
        if rec.sparse_points is None:
            return np.zeros((0, 3)), np.zeros((0, 3), np.uint8), np.zeros(0, int)
        return rec.sparse_points, rec.sparse_colors, np.full(len(rec.sparse_points), 3)
    pts, cols, vids = [], [], []
    budget = max_points // max(len(rec.views), 1)
    for vi, v in enumerate(rec.views):
        if v.depth is None:
            continue
        P, flat = backproject(v.depth, v.K, v.T_wc, step=step, mask=v.valid)
        if len(P) == 0:
            continue
        if len(P) > budget:
            keep = np.random.default_rng(vi).choice(len(P), budget, replace=False)
            P, flat = P[keep], flat[keep]
        h, w = v.depth.shape
        if v.color is not None:
            c = v.color.reshape(-1, 3)[flat]
        else:
            c = np.full((len(P), 3), 160, np.uint8)
        pts.append(P)
        cols.append(c)
        vids.append(np.full(len(P), vi, np.int32))
    if not pts:
        return np.zeros((0, 3)), np.zeros((0, 3), np.uint8), np.zeros(0, int)
    P = np.concatenate(pts)
    C = np.concatenate(cols)
    V = np.concatenate(vids)
    # support = number of distinct views observing a point's neighbourhood (removes single-view floaters).
    # Sensor depth is precise, so support is counted at the output voxel; stereo/model depth carries
    # centimetre noise, so agreement is checked on a coarser 5 cm grid.
    sv = voxel if rec.method == "lidar" else max(voxel, 0.05)
    keys = np.floor(P / sv).astype(np.int64)
    keys -= keys.min(0)
    dims = keys.max(0) + 1
    flat = (keys[:, 0] * dims[1] + keys[:, 1]) * dims[2] + keys[:, 2]
    pair = np.unique(np.stack([flat, V], 1), axis=0)
    vox, counts = np.unique(pair[:, 0], return_counts=True)
    sup_pt = counts[np.searchsorted(vox, flat)]
    min_support = 1 if rec.method == "lidar" else 2
    keep_pt = sup_pt >= min_support
    Pd, Cd, _ = voxel_downsample(P[keep_pt], voxel, C[keep_pt], W=sup_pt[keep_pt].astype(float))
    if len(Pd) == 0:
        return Pd, Cd if Cd is not None else np.zeros((0, 3), np.uint8), np.zeros(0, int)
    k2 = np.floor(Pd / sv).astype(np.int64) - np.floor(P[keep_pt] / sv).astype(np.int64).min(0)
    flat2 = (k2[:, 0] * dims[1] + k2[:, 1]) * dims[2] + k2[:, 2]
    idx = np.clip(np.searchsorted(vox, flat2), 0, len(vox) - 1)
    sup = np.where(vox[idx] == flat2, counts[idx], min_support)
    inl = radius_outlier_mask(Pd, voxel * 3, 3)
    return Pd[inl], Cd[inl], sup[inl]


def tsdf_mesh(rec: Reconstruction, points: np.ndarray, colors: np.ndarray, T_plan: np.ndarray | None = None,
              voxel: float = 0.04, trunc_vox: float = 3.0, max_views: int = 120,
              max_band_voxels: int = 4_000_000) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Narrow-band TSDF fusion + marching cubes. Returns (vertices, faces, colours) in the reconstruction frame
    (or the plan frame when ``T_plan`` is given)."""
    try:
        from skimage.measure import marching_cubes
    except ImportError:
        log.info("scikit-image not installed: skipping the scan mesh")
        return None
    from scipy import ndimage
    from scipy.spatial import cKDTree

    if not rec.dense or len(points) < 1000:
        return None
    trunc = voxel * trunc_vox
    lo = points.min(0) - 2 * trunc
    hi = points.max(0) + 2 * trunc
    while True:
        dims = np.ceil((hi - lo) / voxel).astype(int) + 1
        if dims.prod() <= 60_000_000:
            break
        voxel *= 1.25
        trunc = voxel * trunc_vox
    occ = np.zeros(dims, bool)
    idx = np.floor((points - lo) / voxel).astype(int)
    occ[idx[:, 0], idx[:, 1], idx[:, 2]] = True
    band = ndimage.binary_dilation(occ, iterations=int(np.ceil(trunc_vox)))
    band_idx = np.argwhere(band)
    if len(band_idx) > max_band_voxels:
        log.info("TSDF band too large (%d voxels); skipping the mesh", len(band_idx))
        return None
    centres = lo + (band_idx + 0.5) * voxel
    tsdf = np.ones(len(centres), np.float32)
    weight = np.zeros(len(centres), np.float32)
    views = [v for v in rec.views if v.depth is not None]
    if len(views) > max_views:
        views = [views[i] for i in np.linspace(0, len(views) - 1, max_views).round().astype(int)]
    for v in views:
        T_cw = np.linalg.inv(v.T_wc)
        Pc = transform(T_cw, centres)
        z = Pc[:, 2]
        front = z > 0.1
        u = np.full(len(z), -1)
        vv = np.full(len(z), -1)
        u[front] = np.floor(v.K[0, 0] * Pc[front, 0] / z[front] + v.K[0, 2]).astype(int)
        vv[front] = np.floor(v.K[1, 1] * Pc[front, 1] / z[front] + v.K[1, 2]).astype(int)
        h, w = v.depth.shape
        ok = front & (u >= 0) & (u < w) & (vv >= 0) & (vv < h)
        d = np.full(len(z), np.nan, np.float32)
        d[ok] = v.depth[vv[ok], u[ok]]
        if v.valid is not None:
            vm = np.zeros(len(z), bool)
            vm[ok] = v.valid[vv[ok], u[ok]]
            d[~vm] = np.nan
        sdf = d - z
        upd = np.isfinite(sdf) & (sdf > -trunc)
        val = np.clip(sdf[upd] / trunc, -1.0, 1.0)
        w_new = weight[upd] + 1.0
        tsdf[upd] = (tsdf[upd] * weight[upd] + val) / w_new
        weight[upd] = w_new
    vol = np.ones(dims, np.float32)
    seen = np.zeros(dims, bool)
    vol[band_idx[:, 0], band_idx[:, 1], band_idx[:, 2]] = tsdf
    seen[band_idx[:, 0], band_idx[:, 1], band_idx[:, 2]] = weight > 0
    if not seen.any():
        return None
    try:
        verts, faces, _, _ = marching_cubes(vol, level=0.0, spacing=(voxel, voxel, voxel), mask=seen)
    except (ValueError, RuntimeError):
        return None
    verts = verts + lo + voxel / 2
    if len(faces) == 0:
        return None
    vcol = colors[cKDTree(points).query(verts)[1]] if len(colors) else np.full((len(verts), 3), 180, np.uint8)
    if T_plan is not None:
        verts = transform(T_plan, verts)
    return verts, faces, vcol
