"""Photoreal layer: Gaussian splatting with gsplat (Apache 2.0) on a CUDA worker.

Outputs (in plan coordinates, metres):
* ``splat.ply`` — standard 3D Gaussian Splatting PLY (full quality, for desktop / export);
* ``splat_web.splat`` — 32-byte-per-splat format decimated to ``SDT_SPLAT_WEB_GAUSSIANS`` (streams in seconds);
* ``splat_noceiling.splat`` — the web splat without the ceiling, for the cut view (DT-FR-23).
Without gsplat/CUDA a *point splat* preview is written from the fused colour cloud so the photoreal toggle
still shows the real space (marked ``"kind": "points"`` in the twin assets).
"""
from __future__ import annotations

import json
import logging
import math
import shutil
from pathlib import Path
from typing import Any

import numpy as np

from ..config import get_settings
from ..db import SessionLocal
from ..jobs.queue import JobContext
from ..models import Twin
from ..storage import get_storage
from .capabilities import capabilities, torch_device

log = logging.getLogger("sdt.splat")
SH_C0 = 0.28209479177387814


# ------------------------------------------------------------------------------------------------ writers
def write_splat(path: Path, means: np.ndarray, scales: np.ndarray, rgb: np.ndarray, alpha: np.ndarray,
                quats: np.ndarray) -> int:
    """antimatter15 ``.splat``: position f32×3, scale f32×3 (linear), RGBA u8×4, rotation u8×4 (w, x, y, z)."""
    n = len(means)
    order = np.argsort(-(alpha * np.prod(scales, axis=1)))  # most important first (progressive loading)
    q = quats[order]
    q = q / np.maximum(np.linalg.norm(q, axis=1, keepdims=True), 1e-12)
    rec = np.empty(n, dtype=[("p", "<f4", 3), ("s", "<f4", 3), ("c", "u1", 4), ("r", "u1", 4)])
    rec["p"] = means[order]
    rec["s"] = scales[order]
    rec["c"][:, :3] = np.clip(rgb[order] * 255, 0, 255).astype(np.uint8)
    rec["c"][:, 3] = np.clip(alpha[order] * 255, 0, 255).astype(np.uint8)
    rec["r"] = np.clip(q * 128 + 128, 0, 255).astype(np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(rec.tobytes())
    return n


def write_3dgs_ply(path: Path, means: np.ndarray, log_scales: np.ndarray, sh0: np.ndarray, logit_opacity: np.ndarray,
                   quats: np.ndarray) -> None:
    n = len(means)
    names = ["x", "y", "z", "nx", "ny", "nz", "f_dc_0", "f_dc_1", "f_dc_2", "opacity", "scale_0", "scale_1",
             "scale_2", "rot_0", "rot_1", "rot_2", "rot_3"]
    arr = np.zeros((n, len(names)), np.float32)
    arr[:, 0:3] = means
    arr[:, 6:9] = sh0
    arr[:, 9] = logit_opacity
    arr[:, 10:13] = log_scales
    arr[:, 13:17] = quats
    header = "ply\nformat binary_little_endian 1.0\n" + f"element vertex {n}\n" + \
             "".join(f"property float {nm}\n" for nm in names) + "end_header\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.write(header.encode("ascii"))
        f.write(arr.tobytes())


def decimate(means: np.ndarray, *arrays: np.ndarray, importance: np.ndarray, keep: int) -> tuple[np.ndarray, ...]:
    if len(means) <= keep:
        return (means, *arrays)
    idx = np.argsort(-importance)[:keep]
    return (means[idx], *(a[idx] for a in arrays))


def points_to_splats(P: np.ndarray, C_bgr: np.ndarray, out_dir: Path, ceiling: float | None, web_n: int,
                     size: float = 0.012) -> dict[str, Any]:
    """CPU fallback: every fused point becomes a small isotropic splat (a dense coloured preview)."""
    if len(P) == 0:
        return {}
    rgb = C_bgr[:, ::-1].astype(np.float32) / 255.0
    rng = np.random.default_rng(0)
    if len(P) > web_n:
        idx = rng.choice(len(P), web_n, replace=False)
        P, rgb = P[idx], rgb[idx]
    scales = np.full((len(P), 3), size, np.float32)
    alpha = np.full(len(P), 0.95, np.float32)
    quats = np.tile(np.array([1.0, 0, 0, 0], np.float32), (len(P), 1))
    out = {"kind": "points", "count": int(len(P))}
    write_splat(out_dir / "splat_web.splat", P, scales, rgb, alpha, quats)
    if ceiling:
        m = P[:, 2] < ceiling - 0.25
        write_splat(out_dir / "splat_noceiling.splat", P[m], scales[m], rgb[m], alpha[m], quats[m])
    return out


# ------------------------------------------------------------------------------------------------ training
def train_gaussians(images: list[np.ndarray], masks: list[np.ndarray | None], Ks: list[np.ndarray],
                    T_wcs: list[np.ndarray], init_P: np.ndarray, init_rgb: np.ndarray, iterations: int,
                    progress=None) -> dict[str, np.ndarray]:  # pragma: no cover - requires CUDA + gsplat
    import torch
    from gsplat import rasterization
    from gsplat.strategy import DefaultStrategy
    from scipy.spatial import cKDTree

    dev = torch_device() or "cuda"
    n0 = min(len(init_P), 400_000)
    sel = np.random.default_rng(0).choice(len(init_P), n0, replace=False) if len(init_P) > n0 else np.arange(len(init_P))
    P0, c0 = init_P[sel], init_rgb[sel]
    d, _ = cKDTree(P0).query(P0, k=4)
    nn = np.clip(d[:, 1:].mean(1), 1e-3, 0.2)
    centre = P0.mean(0)
    scene_scale = float(np.percentile(np.linalg.norm(P0 - centre, axis=1), 90)) * 1.1
    t = lambda a: torch.tensor(a, dtype=torch.float32, device=dev)  # noqa: E731
    params = torch.nn.ParameterDict({
        "means": torch.nn.Parameter(t(P0)),
        "scales": torch.nn.Parameter(t(np.log(np.repeat(nn[:, None], 3, 1)))),
        "quats": torch.nn.Parameter(t(np.tile([1.0, 0, 0, 0], (len(P0), 1)))),
        "opacities": torch.nn.Parameter(t(np.full(len(P0), math.log(0.1 / 0.9)))),
        "sh0": torch.nn.Parameter(t(((c0 - 0.5) / SH_C0)[:, None, :])),
    })
    lrs = {"means": 1.6e-4 * scene_scale, "scales": 5e-3, "quats": 1e-3, "opacities": 5e-2, "sh0": 2.5e-3}
    optimizers = {k: torch.optim.Adam([{"params": params[k], "lr": lr, "name": k}], eps=1e-15) for k, lr in lrs.items()}
    strategy = DefaultStrategy(verbose=False)
    strategy.check_sanity(params, optimizers)
    state = strategy.initialize_state(scene_scale=scene_scale)
    gts = [t(img[:, :, ::-1].astype(np.float32) / 255.0) for img in images]
    valid = [t((~m).astype(np.float32))[..., None] if m is not None else None for m in masks]
    Kt = [t(K) for K in Ks]
    viewmats = [t(np.linalg.inv(T)) for T in T_wcs]
    rng = np.random.default_rng(1)
    for step in range(iterations):
        i = int(rng.integers(len(gts)))
        h, w = gts[i].shape[:2]
        renders, _, info = rasterization(
            means=params["means"], quats=params["quats"], scales=torch.exp(params["scales"]),
            opacities=torch.sigmoid(params["opacities"]), colors=params["sh0"], viewmats=viewmats[i][None],
            Ks=Kt[i][None], width=w, height=h, sh_degree=0, packed=False)
        strategy.step_pre_backward(params, optimizers, state, step, info)
        err = torch.abs(renders[0] - gts[i])
        if valid[i] is not None:
            err = err * valid[i]
        loss = err.mean()
        loss.backward()
        for opt in optimizers.values():
            opt.step()
            opt.zero_grad(set_to_none=True)
        strategy.step_post_backward(params, optimizers, state, step, info, packed=False)
        if progress and step % 200 == 0:
            progress(step / iterations, f"training splats {step}/{iterations} ({len(params['means'])} gaussians)")
    with torch.no_grad():
        return {
            "means": params["means"].cpu().numpy(), "log_scales": params["scales"].cpu().numpy(),
            "quats": params["quats"].cpu().numpy(), "logit_opacity": params["opacities"].cpu().numpy(),
            "sh0": params["sh0"][:, 0, :].cpu().numpy(),
        }


def export_gaussians(g: dict[str, np.ndarray], out_dir: Path, ceiling: float | None) -> dict[str, Any]:
    s = get_settings()
    alpha = 1 / (1 + np.exp(-g["logit_opacity"]))
    keep = alpha > 0.03
    g = {k: v[keep] for k, v in g.items()}
    alpha = alpha[keep]
    scales = np.exp(g["log_scales"])
    importance = alpha * np.prod(scales, axis=1) ** (1 / 3)
    means, ls, sh0, lo, q, a = decimate(g["means"], g["log_scales"], g["sh0"], g["logit_opacity"], g["quats"], alpha,
                                       importance=importance, keep=s.splat_max_gaussians)
    write_3dgs_ply(out_dir / "splat.ply", means, ls, sh0, lo, q)
    rgb = np.clip(0.5 + SH_C0 * sh0, 0, 1)
    sc = np.exp(ls)
    imp = a * np.prod(sc, axis=1) ** (1 / 3)
    wm, wsc, wrgb, wa, wq = decimate(means, sc, rgb, a, q, importance=imp, keep=s.splat_web_gaussians)
    write_splat(out_dir / "splat_web.splat", wm, wsc, wrgb, wa, wq)
    if ceiling:
        m = wm[:, 2] < ceiling - 0.25
        write_splat(out_dir / "splat_noceiling.splat", wm[m], wsc[m], wrgb[m], wa[m], wq[m])
    return {"kind": "gaussians", "count": int(len(means)), "web_count": int(len(wm))}


def gsplat_available() -> bool:
    return bool(capabilities()["gsplat"])


def train_splat_job(ctx: JobContext) -> dict[str, Any]:  # pragma: no cover - GPU job
    """Runs after the scan job: keyframes and cameras were kept in storage under ``twins/<id>/splat_input``."""
    import cv2

    twin_id = ctx.payload["twin_id"]
    store = get_storage()
    with SessionLocal() as db:
        twin = db.get(Twin, twin_id)
        prefix = (twin.assets or {}).get("splat_input")
        ceiling = (twin.dimension_report or {}).get("ceiling_height")
    if not prefix:
        raise ValueError("no splat input stored for this twin")
    work = get_settings().data_dir / "work" / f"splat_{twin_id}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    cams = json.loads(store.get_bytes(f"{prefix}/cameras.json"))
    images, masks, Ks, Ts = [], [], [], []
    for c in cams["views"]:
        img = cv2.imdecode(np.frombuffer(store.get_bytes(c["image"]), np.uint8), cv2.IMREAD_COLOR)
        m = None
        if c.get("mask"):
            m = cv2.imdecode(np.frombuffer(store.get_bytes(c["mask"]), np.uint8), cv2.IMREAD_GRAYSCALE) > 0
        images.append(img)
        masks.append(m)
        Ks.append(np.array(c["K"]))
        Ts.append(np.array(c["T_wc"]))
    from .geometry3d import read_ply_points

    pts_path = store.local_path(f"twins/{twin_id}/points.ply")
    P, C = read_ply_points(pts_path)
    rgb = (C[:, ::-1] if C is not None else np.full((len(P), 3), 160)).astype(np.float32) / 255.0
    ctx.progress(0.02, "splat", "training Gaussian splats")
    g = train_gaussians(images, masks, Ks, Ts, P, rgb, get_settings().splat_iterations,
                        progress=lambda p, m: ctx.progress(0.02 + 0.9 * p, "splat", m))
    info = export_gaussians(g, work, ceiling)
    assets = {}
    for name in ("splat.ply", "splat_web.splat", "splat_noceiling.splat"):
        f = work / name
        if f.exists():
            key = f"twins/{twin_id}/{name}"
            store.put_file(key, f, "application/octet-stream")
            assets[name.split(".")[0]] = key
    with SessionLocal() as db:
        twin = db.get(Twin, twin_id)
        twin.assets = {**(twin.assets or {}), **assets, "splat_info": info}
        db.commit()
    shutil.rmtree(work, ignore_errors=True)
    return info

