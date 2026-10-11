"""Similarity transforms of whole layouts (scale correction after a reference distance, plan alignment)."""
from __future__ import annotations

import math

import numpy as np

from ..schemas.layout import Layout, normalize_angle


def similarity_from_pairs(src: list[tuple[float, float]], dst: list[tuple[float, float]],
                          allow_scale: bool = True) -> tuple[float, float, float, float]:
    """Least-squares 2D similarity (Umeyama). Returns ``(scale, rotation, tx, ty)`` mapping src → dst."""
    if len(src) != len(dst) or len(src) < 2:
        raise ValueError("need at least two point pairs")
    A, B = np.asarray(src, float), np.asarray(dst, float)
    ma, mb = A.mean(0), B.mean(0)
    A0, B0 = A - ma, B - mb
    var_a = (A0 ** 2).sum() / len(A)
    if var_a < 1e-12:
        raise ValueError("source points are coincident")
    cov = B0.T @ A0 / len(A)
    U, S, Vt = np.linalg.svd(cov)
    D = np.eye(2)
    if np.linalg.det(U) * np.linalg.det(Vt) < 0:
        D[1, 1] = -1
    R = U @ D @ Vt
    s = float(np.trace(np.diag(S) @ D) / var_a) if allow_scale else 1.0
    t = mb - s * R @ ma
    return s, math.atan2(R[1, 0], R[0, 0]), float(t[0]), float(t[1])


def transform_layout(layout: Layout, scale: float = 1.0, rotation: float = 0.0, tx: float = 0.0, ty: float = 0.0,
                     scale_heights: bool = False) -> Layout:
    """Apply p' = s·R(θ)·p + t to every element. Sizes scale with ``scale``; heights only if ``scale_heights``."""
    if scale <= 0 or not math.isfinite(scale):
        raise ValueError("scale must be positive")
    c, s_ = math.cos(rotation), math.sin(rotation)
    hs = scale if scale_heights else 1.0

    def P(p):
        x, y = p
        return (round(scale * (c * x - s_ * y) + tx, 5), round(scale * (s_ * x + c * y) + ty, 5))

    data = layout.model_dump()
    for r in data["rooms"]:
        r["polygon"] = [P(p) for p in r["polygon"]]
        if r.get("ceiling_height"):
            r["ceiling_height"] *= hs
    for w in data["walls"]:
        w["a"], w["b"] = P(w["a"]), P(w["b"])
        w["thickness"] *= scale
        w["height"] *= hs
    for op in data["openings"]:
        op["offset"] *= scale
        op["width"] *= scale
        op["height"] *= hs
        op["sill"] *= hs
    for col in data["columns"]:
        col["center"] = P(col["center"])
        col["size"] = [v * scale for v in col["size"]]
        col["rotation"] = normalize_angle(col["rotation"] + rotation)
        col["height"] *= hs
    for st in data["stairs"]:
        st["polygon"] = [P(p) for p in st["polygon"]]
        st["direction"] = normalize_angle(st["direction"] + rotation)
    for z in data["zones"]:
        z["polygon"] = [P(p) for p in z["polygon"]]
    for k in data["key_points"]:
        k["position"] = P(k["position"])
    for o in data["objects"]:
        o["position"] = P(o["position"])
        o["rotation"] = normalize_angle(o["rotation"] + rotation)
        w, d, h = o["size"]
        o["size"] = [w * scale, d * scale, h * hs]
        o["elevation"] *= hs
    for lv in data["levels"]:
        lv["height"] *= hs
        lv["elevation"] *= hs
    return Layout.model_validate(data)


def scale_factor_from_reference(p1: tuple[float, ...], p2: tuple[float, ...], true_length: float) -> float:
    measured = math.dist(p1, p2)
    if measured < 1e-6:
        raise ValueError("reference points coincide")
    if true_length <= 0:
        raise ValueError("reference length must be positive")
    return true_length / measured
