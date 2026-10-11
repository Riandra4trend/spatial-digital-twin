"""License register per model checkpoint (PRD risk: "many strong 3D models are non-commercial").

Only commercially usable weights may load unless ``SDT_ALLOW_NONCOMMERCIAL_MODELS`` is set (never in prod).
"""
from __future__ import annotations

from ..config import get_settings

REGISTER: dict[str, dict[str, object]] = {
    "facebook/map-anything-apache": {"license": "Apache-2.0", "commercial": True},
    "facebook/map-anything": {"license": "CC-BY-NC-4.0", "commercial": False},
    "rf-detr-seg-preview": {"license": "Apache-2.0", "commercial": True},
    "rf-detr-base": {"license": "Apache-2.0", "commercial": True},
    "manycore-research/SpatialLM": {"license": "CC-BY-NC-4.0", "commercial": False},
    "yunet-2023mar": {"license": "MIT", "commercial": True},
    "yunet": {"license": "MIT", "commercial": True},  # opencv_zoo face_detection_yunet_2023mar.onnx
    # Person detection on CCTV / device frames (opencv_zoo object_detection_yolox_2022nov.onnx, official
    # Megvii yolox_tiny.onnx). Upstream YOLOX and the zoo folder are Apache-2.0.
    "yolox-s": {"license": "Apache-2.0", "commercial": True},
    "yolox-tiny": {"license": "Apache-2.0", "commercial": True},
    # Depth Anything V2: only the Small checkpoints are Apache-2.0 (official README); Base/Large/Giant are
    # CC-BY-NC-4.0 even where a Hugging Face card says otherwise.
    "depth-anything-v2-small": {"license": "Apache-2.0", "commercial": True},
    "depth-anything-v2-small-metric-indoor": {"license": "Apache-2.0", "commercial": True},
    "depth-anything-v2-base": {"license": "CC-BY-NC-4.0", "commercial": False},
    "depth-anything-v2-large": {"license": "CC-BY-NC-4.0", "commercial": False},
    "gsplat": {"license": "Apache-2.0", "commercial": True},
    "colmap": {"license": "BSD-3-Clause", "commercial": True},
    "glomap": {"license": "BSD-3-Clause", "commercial": True},
    "depth-anything-3": {"license": "check checkpoint (some are CC-BY-NC)", "commercial": None},
    "sam3": {"license": "SAM License (check terms)", "commercial": None},
}


class LicenseError(RuntimeError):
    pass


def assert_commercial(checkpoint: str) -> None:
    entry = REGISTER.get(checkpoint)
    allowed = get_settings().allow_noncommercial_models
    if entry is None:
        if not allowed:
            raise LicenseError(f"checkpoint '{checkpoint}' is not in the license register; add it after review")
        return
    if entry["commercial"] is not True and not allowed:
        raise LicenseError(f"checkpoint '{checkpoint}' is licensed {entry['license']} and cannot be shipped")
