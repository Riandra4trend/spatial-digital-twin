"""What the reconstruction pipeline can use on this machine (shown on /ready and in scan quality reports)."""
from __future__ import annotations

import importlib.util
import shutil
from functools import lru_cache
from typing import Any

from ..config import get_settings


def _has(mod: str) -> bool:
    try:
        return importlib.util.find_spec(mod) is not None
    except (ImportError, ValueError):
        return False


@lru_cache
def torch_device() -> str | None:
    if not _has("torch"):
        return None
    try:
        import torch

        pref = get_settings().torch_device
        if pref != "auto":
            return pref
        if torch.cuda.is_available():
            return "cuda"
        if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            return "mps"
        return "cpu"
    except Exception:  # pragma: no cover - broken torch install / blocked DLLs
        return None


def open3d_usable() -> bool:
    if not _has("open3d"):
        return False
    try:
        import open3d  # noqa: F401

        return True
    except Exception:  # e.g. DLL blocked by an application-control policy
        return False


def person_detector_name() -> str | None:
    """Name of the CPU person detector that would load (``yolox-s``/``yolox-tiny``), without loading it."""
    try:
        from ..vision.person_detector import detector_name
    except ImportError:  # pragma: no cover - vision package missing in a partial install
        return None
    try:
        return detector_name()
    except Exception:  # noqa: BLE001 - a capability probe must never break /ready
        return None


def mono_depth_available() -> bool:
    """onnxruntime importable and a Depth Anything V2 metric-indoor ONNX file present (not loaded here)."""
    if not _has("onnxruntime"):
        return False
    try:
        from ..vision.mono_depth import find_model

        return find_model() is not None
    except Exception:  # noqa: BLE001
        return False


@lru_cache
def capabilities() -> dict[str, Any]:
    s = get_settings()
    dev = torch_device()
    return {
        "torch_device": dev,
        "mapanything": _has("mapanything") and dev is not None,
        "mapanything_checkpoint": s.mapanything_checkpoint,
        "rfdetr": _has("rfdetr") and dev is not None,
        "person_detector_onnx": bool(s.person_detector_onnx and s.person_detector_onnx.exists()),
        "face_detector_onnx": bool(s.face_detector_onnx and s.face_detector_onnx.exists()),
        "gsplat": _has("gsplat") and dev == "cuda",
        "depth_anything": _has("depth_anything_3"),
        "colmap": shutil.which(s.colmap_bin) is not None,
        "glomap": shutil.which(s.glomap_bin) is not None,
        "open3d": open3d_usable(),
        "skimage": _has("skimage"),
        "ortools": _has("ortools"),
        # CPU paths: structure-from-motion (OpenCV, always there), mono depth (onnxruntime + model file),
        # person detector (YOLOX via cv2.dnn; model name or None)
        "sfm_cpu": True,
        "onnxruntime": _has("onnxruntime"),
        "mono_depth": mono_depth_available(),
        "person_detector": person_detector_name(),
    }


def refresh() -> dict[str, Any]:
    capabilities.cache_clear()
    torch_device.cache_clear()
    return capabilities()
