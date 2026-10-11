"""MapAnything (Meta) feed-forward metric reconstruction — the reconstruction core in the PRD.

Only the Apache-2.0 checkpoint ``facebook/map-anything-apache`` may load (license register). Device poses,
intrinsics and sensor depth are passed as conditioning when the capture app provided them, which tightens the
metric scale. Long walkthroughs are processed in overlapping chunks; chunks are tied together through the
device poses (Umeyama on camera centres) or, without poses, through their shared views.
"""
from __future__ import annotations

import logging

import numpy as np

from ...config import get_settings
from ..bundle import CaptureBundle, PipelineError
from ..capabilities import torch_device
from ..frames import Keyframe
from ..geometry3d import umeyama
from ..licenses import assert_commercial
from .base import Reconstruction, View

log = logging.getLogger("sdt.mapanything")
CHUNK = 48
OVERLAP = 8
_model = None


def _load():  # pragma: no cover - needs torch + mapanything + weights
    global _model
    if _model is None:
        import torch
        from mapanything.models import MapAnything

        ckpt = get_settings().mapanything_checkpoint
        assert_commercial(ckpt)
        _model = MapAnything.from_pretrained(ckpt).to(torch_device() or "cpu").eval()
    return _model


def _views_input(chunk: list[Keyframe], bundle: CaptureBundle, masks: dict[int, np.ndarray]):  # pragma: no cover
    import cv2
    import torch

    dev = torch_device() or "cpu"
    out = []
    for kf in chunk:
        rgb = kf.image()[:, :, ::-1].copy()
        v = {"img": rgb, "intrinsics": torch.tensor(kf.K, dtype=torch.float32)}
        if kf.T_wc is not None:
            v["camera_poses"] = torch.tensor(kf.T_wc, dtype=torch.float32)
            v["is_metric_scale"] = torch.tensor([True], device=dev)
        if kf.meta is not None and bundle.has_depth:
            d = bundle.read_depth(kf.meta)
            if d is not None:
                depth = cv2.resize(np.nan_to_num(d[0], nan=0.0), kf.size, interpolation=cv2.INTER_NEAREST)
                v["depth_z"] = torch.tensor(depth, dtype=torch.float32)
        out.append(v)
    return out


def _infer(chunk: list[Keyframe], bundle: CaptureBundle, masks: dict[int, np.ndarray]) -> list[View]:  # pragma: no cover
    import cv2
    import torch
    from mapanything.utils.image import preprocess_inputs

    model = _load()
    views_in = preprocess_inputs(_views_input(chunk, bundle, masks))
    with torch.no_grad():
        preds = model.infer(views_in, memory_efficient_inference=True, use_amp=True, amp_dtype="bf16",
                            apply_mask=True, mask_edges=True, apply_confidence_mask=False)
    out = []
    for kf, p in zip(chunk, preds):
        depth = p["depth_z"][0, ..., 0].float().cpu().numpy()
        K = p["intrinsics"][0].float().cpu().numpy()
        T = p["camera_poses"][0].float().cpu().numpy().astype(np.float64)
        conf = p["conf"][0].float().cpu().numpy()
        valid = p["mask"][0, ..., 0].bool().cpu().numpy()
        img = (p["img_no_norm"][0].float().cpu().numpy() * (255.0 if p["img_no_norm"].max() <= 1.0 else 1.0))
        color = np.clip(img, 0, 255).astype(np.uint8)[:, :, ::-1].copy()
        h, w = depth.shape
        thr = np.percentile(conf[valid], 10) if valid.any() else 0.0
        valid &= conf >= thr
        m = masks.get(kf.idx)
        if m is not None:
            valid &= ~cv2.resize(m.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST).astype(bool)
        cn = conf / (conf.max() + 1e-6)
        out.append(View(kf=kf, K=K, T_wc=T, depth=depth, conf=cn, color=color, valid=valid))
    return out


def reconstruct_mapanything(keyframes: list[Keyframe], bundle: CaptureBundle, masks: dict[int, np.ndarray],
                            progress=None) -> Reconstruction:  # pragma: no cover - GPU path
    if len(keyframes) < 3:
        raise PipelineError("too few keyframes")
    has_ar = all(k.T_wc is not None for k in keyframes)
    starts = list(range(0, max(1, len(keyframes) - OVERLAP), CHUNK - OVERLAP)) or [0]
    views: list[View] = []
    residuals = []
    prev: list[View] | None = None
    for ci, s in enumerate(starts):
        chunk = keyframes[s:s + CHUNK]
        cv = _infer(chunk, bundle, masks)
        centres = np.array([v.T_wc[:3, 3] for v in cv])
        if has_ar:
            target = np.array([k.T_wc[:3, 3] for k in chunk])
            sc, R, t, rms = umeyama(centres, target, with_scale=True)
            residuals.append(rms)
        elif prev is not None:
            shared = {v.kf.idx: v for v in prev}
            pairs = [(v.T_wc[:3, 3], shared[v.kf.idx].T_wc[:3, 3]) for v in cv if v.kf.idx in shared]
            if len(pairs) < 3:
                raise PipelineError("chunks of the walkthrough could not be linked")
            sc, R, t, rms = umeyama(np.array([a for a, _ in pairs]), np.array([b for _, b in pairs]))
            residuals.append(rms)
        else:
            sc, R, t = 1.0, np.eye(3), np.zeros(3)
        S = np.eye(4)
        S[:3, :3] = sc * R
        S[:3, 3] = t
        for v in cv:
            T = S @ v.T_wc
            T[:3, :3] /= sc  # keep a rigid rotation; scale goes into depth
            v.T_wc = T
            v.depth = v.depth * sc
        have = {v.kf.idx for v in views}
        views.extend(v for v in cv if v.kf.idx not in have)
        prev = cv
        if progress:
            progress((ci + 1) / len(starts), f"MapAnything chunk {ci + 1}/{len(starts)}")
    return Reconstruction(views=views, method="mapanything", world="ar" if has_ar else "arbitrary", metric=True,
                          scale_source="device_poses" if has_ar else "model",
                          diagnostics={"chunks": len(starts), "alignment_rms_m": float(np.max(residuals)) if residuals else 0.0,
                                       "checkpoint": get_settings().mapanything_checkpoint})
