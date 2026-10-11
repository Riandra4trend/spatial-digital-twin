from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ..frames import Keyframe


@dataclass
class View:
    kf: Keyframe
    K: np.ndarray                    # intrinsics at the depth-map resolution
    T_wc: np.ndarray                 # camera-to-world in the reconstruction frame (OpenCV axes)
    depth: np.ndarray | None = None  # z-depth (m) HxW
    conf: np.ndarray | None = None   # 0..1 HxW
    color: np.ndarray | None = None  # BGR at the depth-map resolution
    valid: np.ndarray | None = None  # bool HxW (people removed, low confidence removed)


@dataclass
class Reconstruction:
    """Output of a reconstruction backend.

    ``lab`` carries extra visual material for the Pipeline Lab (stored by the pipeline under the
    ``reconstruction`` stage). Each item is a dict with ``kind``, ``name`` (short, storage-key safe), ``label``
    and one payload:

    * ``{"kind": "image", "name": "matches", "label": "Feature matches", "bgr": ndarray}``: a BGR uint8 image.
      Optional ``"people": False`` marks images that cannot show people (plots, top-down maps, colour-mapped
      depth), which may be stored even when no face/person blurrer is installed; anything else must pass
      through the blurrer.
    * ``{"kind": "json", "name": "sfm", "label": "…", "data": {...}}``: JSON-serialisable data.
    """

    views: list[View]
    method: str
    world: str            # "ar": gravity-aligned metric AR world (y up) · "arbitrary": SfM/model frame
    metric: bool
    scale_source: str     # lidar | device_poses | model | prior | unknown
    sparse_points: np.ndarray | None = None
    sparse_colors: np.ndarray | None = None
    diagnostics: dict[str, Any] = field(default_factory=dict)
    lab: list[dict[str, Any]] = field(default_factory=list)

    @property
    def dense(self) -> bool:
        return sum(1 for v in self.views if v.depth is not None) >= max(3, len(self.views) // 3)
