"""Device poses (ARKit/ARCore) + sensor depth (LiDAR / ToF / ARCore depth): no learning needed."""
from __future__ import annotations

import numpy as np

from ..bundle import CaptureBundle, PipelineError
from ..frames import Keyframe
from .base import Reconstruction, View


def reconstruct_lidar(keyframes: list[Keyframe], bundle: CaptureBundle, masks: dict[int, np.ndarray],
                      min_conf: int = 1) -> Reconstruction:
    import cv2

    views: list[View] = []
    for kf in keyframes:
        if kf.meta is None or kf.T_wc is None:
            continue
        d = bundle.read_depth(kf.meta)
        if d is None:
            continue
        depth, conf = d
        dh, dw = depth.shape
        K = kf.K.copy()
        K[0] *= dw / kf.size[0]
        K[1] *= dh / kf.size[1]
        color = cv2.resize(kf.image(), (dw, dh), interpolation=cv2.INTER_AREA)
        valid = np.isfinite(depth) & (depth > 0.15) & (depth < 6.0)  # LiDAR is reliable up to ~5 m
        if conf is not None:
            valid &= conf >= min_conf
        m = masks.get(kf.idx)
        if m is not None:
            valid &= ~cv2.resize(m.astype(np.uint8), (dw, dh), interpolation=cv2.INTER_NEAREST).astype(bool)
        cnorm = (conf.astype(np.float32) / 2.0) if conf is not None else np.ones_like(depth)
        views.append(View(kf=kf, K=K, T_wc=kf.T_wc, depth=depth, conf=cnorm, color=color, valid=valid))
    if len(views) < 5:
        raise PipelineError("too few frames with depth for a LiDAR reconstruction")
    src = bundle.depth_source or "lidar"
    return Reconstruction(views=views, method="lidar", world="ar", metric=True,
                          scale_source="lidar" if src in ("lidar", "tof") else "device_poses",
                          diagnostics={"views": len(views), "depth_source": src})
