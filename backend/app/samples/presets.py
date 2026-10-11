"""Plans, camera calibrations and ground-truth settings made for the real sample data.

The Intel IoT Devkit clips come without any camera information, so their plans and calibrations were made by looking
at the footage. Both are **approximate**:

* **Studio** (``people-detection.mp4``, 768×432): a wide-angle camera high on the front wall looks at the back wall of
  an empty room with a wooden floor, a door at the back left, two windows and a pilaster. The floorboards' vanishing
  point (339, -134) and their spacing (about 10 px wide at the back wall, 16 px at the bottom) both give
  f·tan(tilt) ≈ 345 px; people standing at the back wall measure about 94 px per metre. With a mounting height of
  3.0 m this is a 76° lens (f ≈ 490 px) tilted 35° down, the back wall 4.3 m away and the room 8.05 m wide. The same
  model, without being fitted to them, puts the door top at 2.0 m and the window sills at 0.6 m, and people tracked
  through the clip walk at a median 1.0 m/s (90th percentile 1.4 m/s).
* **Crockery aisle** (``store-aisle-detection.mp4``, 720×404): a camera about 2.5 m up looks along a long display
  table with a narrow aisle on each side. The shelf lines' vanishing point (344, -27) gives f·tan(tilt) ≈ 229 px; a
  least-squares fit to 130 shoppers' heights gives a 54° lens (f ≈ 704 px) tilted 18° down at 2.48 m: a 1.85 m wide
  display table with a 1.25 m aisle on the left and a 0.7 m aisle on the right, 16 m to the far cross aisle. The
  lens bends the left edge of the picture, so the left wall is placed where shoppers browsing those shelves stand.

The image↔floor point pairs below come from those camera models at visible features (door edge, pilaster, room
corner, table edges, a column), so the Calibrate wizard shows them and they can be refined by hand. Lens
distortion is not modelled: expect errors of up to about half a metre near the image edges.

The TUM external camera (``cctv-tum-office``) is deliberately left uncalibrated: desks hide people's feet or the frame
cuts them off in almost every detection, and the little floor that is visible holds no four features that can be
matched reliably to the scanned twin. The Cameras page asks for a calibration instead.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..demo_layouts import place, rect, rect_shell
from ..schemas.layout import Column, KeyPoint, Layout, Opening, Zone, default_constraints
from .catalog import TUM_GROUNDTRUTH, TUM_OFFICE_SPACE


@dataclass(frozen=True)
class CameraPreset:
    """A calibration for a sample camera: image points (pixels of ``image_size``) and the same points on the plan."""

    image_size: tuple[int, int]
    image_points: tuple[tuple[float, float], ...]
    floor_points: tuple[tuple[float, float], ...]
    notes: str
    settings: dict[str, Any] = field(default_factory=dict)  # stream settings (live/streams.py)


@dataclass(frozen=True)
class GroundTruth:
    """Where a walkthrough sample's true camera path comes from (TUM motion capture)."""

    trajectory_file: str                     # catalog file name of the ground-truth trajectory
    frame_timestamps: Callable[[], list[float]]  # time of every frame of the walkthrough video, in its order
    dataset: str = "TUM RGB-D fr1_room motion capture"


def _fr1_room_timestamps() -> list[float]:
    from .tum import fr1_room_rgb_timestamps

    return fr1_room_rgb_timestamps()


# --------------------------------------------------------------------------------------------- plans
def studio_layout() -> Layout:
    """The empty studio of ``people-detection.mp4``: 8.05 × 4.35 m inside, camera high on the front (south) wall."""
    W, H = 8.25, 4.55
    walls, room = rect_shell(W, H)
    room = room.model_copy(update={"name": "Studio"})
    openings = [  # w3 runs along the back wall from (W, H) to (0, H): offsets are measured from the right
        Opening(id="door_studio", wall_id="w3", offset=7.6, width=0.9, height=2.0, is_entrance=True, is_exit=True,
                swing="in"),
        Opening(id="win_left", wall_id="w3", offset=6.65, width=0.9, kind="window", height=1.8, sill=0.6),
        Opening(id="win_right", wall_id="w3", offset=1.12, width=0.85, kind="window", height=1.8, sill=0.6),
    ]
    return Layout(
        space_type="office", rooms=[room], walls=walls, openings=openings,
        columns=[Column(id="col_pilaster", center=(4.9, 4.3), size=(0.56, 0.3), height=3.0)],
        constraints=default_constraints("office"),
        key_points=[KeyPoint(id="kp_entrance", name="Door", kind="entrance", position=(0.65, 3.9))],
        zones=[
            Zone(id="z_entrance", name="Entrance", kind="entrance", polygon=rect(0.1, 3.25, 1.5, 4.45),
                 color="#42a5f5"),
            Zone(id="z_floor", name="Studio floor", kind="circulation", color="#9ccc65",
                 polygon=[(0.1, 0.1), (8.15, 0.1), (8.15, 4.45), (1.5, 4.45), (1.5, 3.25), (0.1, 3.25)]),
        ],
        metadata={"sample": "cctv-intel-studio", "name": "Studio room (Intel sample video)", "approximate": True,
                  "camera": {"position": [4.25, 0.1], "height_m": 3.0, "looking": "north"}},
    )


def aisle_layout() -> Layout:
    """The crockery aisle of ``store-aisle-detection.mp4``: two aisles beside a long display table, shelves on both
    walls and a cross aisle at the far end (4.75 × 16.4 m inside, camera at the near end)."""
    W, H = 4.95, 16.6
    walls, room = rect_shell(W, H)
    room = room.model_copy(update={"name": "Crockery aisle"})
    openings = [
        Opening(id="pass_left", wall_id="w1", offset=1.18, width=1.1, kind="opening", height=2.4, swing="none",
                is_entrance=True, is_exit=True),
        Opening(id="pass_right", wall_id="w1", offset=4.03, width=0.7, kind="opening", height=2.4, swing="none",
                is_entrance=True, is_exit=True),
        # the cross aisle at the far end continues through the shop on both sides
        Opening(id="cross_right", wall_id="w2", offset=14.7, width=2.4, kind="opening", height=2.4, swing="none",
                is_exit=True),
        Opening(id="cross_left", wall_id="w4", offset=1.9, width=2.4, kind="opening", height=2.4, swing="none",
                is_exit=True),
    ]
    objects = []
    for y in [0.6 + k for k in range(7)] + [8.9 + k for k in range(5)]:  # left shelving, interrupted by a column
        objects.append(place("retail.wall_shelf", 0.325, y, rotation=math.pi / 2, label="Crockery shelf"))
    for k in range(13):
        objects.append(place("retail.wall_shelf", 4.625, 0.6 + k, rotation=-math.pi / 2, label="Bowl shelf"))
    for k in range(9):  # the long central display: two rows of tables
        for x in (2.2, 3.25):
            objects.append(place("retail.display_table", x, 3.2 + 1.2 * k, rotation=math.pi / 2,
                                 label="Crockery display"))
    for x in (0.6, 1.6, 2.6, 3.6, 4.35):
        objects.append(place("retail.wall_shelf", x, 16.275, rotation=math.pi, label="Glassware shelf"))
    return Layout(
        space_type="retail", rooms=[room], walls=walls, openings=openings, objects=objects,
        columns=[Column(id="col_blue", center=(0.45, 7.95), size=(0.6, 0.6), height=3.0)],
        constraints=default_constraints("retail"),
        key_points=[KeyPoint(id="kp_entrance", name="Aisle entrance", kind="entrance", position=(1.18, 0.6)),
                    KeyPoint(id="kp_display", name="Display table", kind="display", position=(2.75, 8.0))],
        zones=[
            Zone(id="z_display", name="Crockery display", kind="display", polygon=rect(1.8, 2.6, 3.65, 13.4),
                 color="#26a69a"),
            Zone(id="z_left", name="Left aisle", kind="circulation", polygon=rect(0.55, 0.1, 1.8, 13.4),
                 color="#9ccc65"),
            Zone(id="z_right", name="Right aisle", kind="circulation", polygon=rect(3.65, 0.1, 4.4, 13.4),
                 color="#9ccc65"),
            Zone(id="z_cross", name="Cross aisle", kind="circulation", polygon=rect(0.1, 13.4, 4.85, 16.05),
                 color="#ffb300"),
        ],
        metadata={"sample": "cctv-intel-aisle", "name": "Crockery aisle (Intel sample video)", "approximate": True,
                  "camera": {"position": [3.1, 0.1], "height_m": 2.48, "looking": "north"}},
    )


PLANS: dict[str, Callable[[], Layout]] = {
    "cctv-intel-studio": studio_layout,
    "cctv-intel-aisle": aisle_layout,
}

# --------------------------------------------------------------------------------------------- calibrations
CAMERA_PRESETS: dict[str, CameraPreset] = {
    "cctv-intel-studio": CameraPreset(
        image_size=(768, 432),
        # door edge and pilaster at the back wall, the back-right corner, and floor points nearer the camera
        image_points=((90, 212), (444, 213), (740, 207), (200, 420), (570, 420), (150, 300), (620, 300)),
        floor_points=((1.09, 4.43), (4.89, 4.41), (8.14, 4.53), (3.02, 1.99), (5.49, 1.99), (2.25, 3.11),
                      (6.27, 3.11)),
        notes=("Approximate: a pinhole model (76° lens, 35° down, 3.0 m high) fitted to the floorboards' vanishing "
               "point, board spacing and people's heights; lens distortion near the image edges is not modelled."),
        settings={"fps_target": 3},
    ),
    "cctv-intel-aisle": CameraPreset(
        image_size=(720, 404),
        # floor at the bottom corners, both edges of the display table, the blue column's base, the table's far end
        image_points=((15, 400), (585, 400), (205, 250), (415, 250), (140, 195), (367, 110)),
        floor_points=((0.99, 3.82), (4.47, 3.82), (1.64, 6.27), (3.62, 6.27), (0.51, 8.0), (3.23, 13.41)),
        notes=("Approximate: a pinhole model (54° lens, 18° down, 2.5 m high) fitted to the shelves' vanishing point "
               "and shoppers' heights; far points (more than 12 m away) are least accurate."),
        settings={"fps_target": 3},
    ),
}

# stream settings for sample cameras without a preset calibration
DEFAULT_CAMERA_SETTINGS: dict[str, Any] = {"fps_target": 3}

UNCALIBRATED_NOTES: dict[str, str] = {
    "cctv-tum-office": ("Not calibrated: desks hide people's feet (or the frame cuts them off) in almost every "
                        "detection, and too little floor is visible to match four points to the scanned twin "
                        "reliably. Calibrate it on the Cameras page once the office twin is published."),
}

# --------------------------------------------------------------------------------------------- ground truth & spaces
GROUND_TRUTH: dict[str, GroundTruth] = {
    "tum-office-video": GroundTruth(TUM_GROUNDTRUTH.name, _fr1_room_timestamps),
    "tum-office-photos": GroundTruth(TUM_GROUNDTRUTH.name, _fr1_room_timestamps),
}

# How the twin of a scan sample was made, added to the Lab verdict when there is nothing to compare it with.
METHOD_NOTES: dict[str, str] = {
    "tum-office-rgbd": ("Depth from the Kinect sensor and camera positions from motion capture, so the twin is metric; "
                        "the dataset has no tape-measured room dimensions to compare it with."),
}

# Publishing a scan sample's twin replaces the space's published twin. The video and photo twins of the TUM office
# only become the published twin when the RGB-D one is not there, so the best twin stays live.
PUBLISH_ONLY_IF_NONE = frozenset({"tum-office-video", "tum-office-photos"})

SPACE_DEFAULTS: dict[str, dict[str, Any]] = {
    TUM_OFFICE_SPACE: {"timezone": "Europe/Berlin"},
}
