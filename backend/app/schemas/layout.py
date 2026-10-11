"""Layout JSON: the single editable description of a space (as-built twin or a design option).

Coordinate frame, shared by the backend, the web editor and every export:

* Plan coordinates in metres. ``x`` and ``y`` span the floor, ``z`` points up; level ``L0``'s floor is ``z = 0``.
* Rotations are radians, counter-clockwise about +z when viewed from above.
* An object's ``position`` is the centre of its footprint and ``size`` is
  ``(width along local x, depth along local y, height)``.
* Three.js (y-up) mapping used by the viewer: ``three = (x, z, -y)`` and ``rotation.y = rotation``.
"""
from __future__ import annotations

import math
import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = 1
MAX_OBJECTS = 5000
MAX_WALLS = 3000

SpaceType = Literal["cafe", "restaurant", "retail", "warehouse", "event", "office", "lobby", "showroom", "other"]
SPACE_TYPES: tuple[str, ...] = SpaceType.__args__  # type: ignore[attr-defined]
ElementSource = Literal["detected", "drawn", "imported", "generated"]

Coord = Annotated[float, Field(ge=-100_000, le=100_000, allow_inf_nan=False)]
Positive = Annotated[float, Field(gt=0, le=1000, allow_inf_nan=False)]
NonNeg = Annotated[float, Field(ge=0, le=1000, allow_inf_nan=False)]
Vec2 = tuple[Coord, Coord]


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def normalize_angle(a: float) -> float:
    """Wrap to [-pi, pi)."""
    return (a + math.pi) % (2 * math.pi) - math.pi


class _Base(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class Level(_Base):
    id: str = "L0"
    name: str = "Ground floor"
    elevation: float = 0.0
    height: Positive = 3.0


class Room(_Base):
    """Interior floor outline (inside face of walls)."""

    id: str = Field(default_factory=lambda: new_id("room"))
    level: str = "L0"
    name: str = "Room"
    polygon: list[Vec2]
    ceiling_height: Positive | None = None
    source: ElementSource = "drawn"
    confidence: float | None = None

    @field_validator("polygon")
    @classmethod
    def _poly(cls, v: list[Vec2]) -> list[Vec2]:
        if len(v) < 3:
            raise ValueError("a room polygon needs at least 3 points")
        return v


class Wall(_Base):
    id: str = Field(default_factory=lambda: new_id("wall"))
    level: str = "L0"
    a: Vec2
    b: Vec2
    thickness: Annotated[float, Field(gt=0, le=3)] = 0.15
    height: Positive = 3.0
    kind: Literal["wall", "partition", "glass", "railing"] = "wall"
    source: ElementSource = "drawn"
    confidence: float | None = None

    @model_validator(mode="after")
    def _length(self) -> "Wall":
        if math.dist(self.a, self.b) < 0.01:
            raise ValueError(f"wall {self.id} is shorter than 1 cm")
        return self

    @property
    def length(self) -> float:
        return math.dist(self.a, self.b)


class Opening(_Base):
    """Door, window or open passage in a wall. ``offset`` is measured from ``wall.a`` to the opening centre."""

    id: str = Field(default_factory=lambda: new_id("open"))
    wall_id: str
    kind: Literal["door", "window", "opening"] = "door"
    offset: NonNeg
    width: Annotated[float, Field(gt=0.1, le=30)] = 0.9
    height: Positive = 2.1
    sill: NonNeg = 0.0
    is_exit: bool = False
    is_entrance: bool = False
    swing: Literal["in", "out", "double", "sliding", "none"] = "in"
    source: ElementSource = "drawn"
    confidence: float | None = None


class Column(_Base):
    id: str = Field(default_factory=lambda: new_id("col"))
    level: str = "L0"
    center: Vec2
    size: tuple[Positive, Positive] = (0.4, 0.4)
    shape: Literal["rect", "round"] = "rect"
    rotation: float = 0.0
    height: Positive = 3.0
    source: ElementSource = "drawn"
    confidence: float | None = None


class Stair(_Base):
    id: str = Field(default_factory=lambda: new_id("stair"))
    level: str = "L0"
    polygon: list[Vec2]
    direction: float = 0.0
    rise: Positive = 3.0
    steps: Annotated[int, Field(ge=1, le=100)] = 18
    to_level: str | None = None
    source: ElementSource = "drawn"
    confidence: float | None = None


ZoneKind = Literal[
    "seating", "queue", "service", "kitchen", "stage", "dance_floor", "entrance", "checkout", "storage",
    "picking", "packing", "office", "meeting", "circulation", "standing", "no_go", "display", "waiting", "other",
]


class Zone(_Base):
    id: str = Field(default_factory=lambda: new_id("zone"))
    level: str = "L0"
    name: str = "Zone"
    kind: ZoneKind = "other"
    polygon: list[Vec2]
    color: str | None = None
    standing_density: Annotated[float, Field(gt=0, le=6)] | None = None  # persons per m², for standing zones
    prd1_zone_id: str | None = None
    updated_at: str | None = None

    @field_validator("polygon")
    @classmethod
    def _poly(cls, v: list[Vec2]) -> list[Vec2]:
        if len(v) < 3:
            raise ValueError("a zone polygon needs at least 3 points")
        return v


KeyPointKind = Literal[
    "entrance", "exit", "kitchen", "counter", "stage", "screen", "display", "checkout", "packing", "dock",
    "restroom", "bar", "buffet", "registration", "other",
]


class KeyPoint(_Base):
    id: str = Field(default_factory=lambda: new_id("kp"))
    level: str = "L0"
    name: str
    kind: KeyPointKind = "other"
    position: Vec2


class ScanBlock(_Base):
    """Geometry for an item that could not be matched to the library (stays a movable scanned block)."""

    points_uri: str | None = None
    mesh_uri: str | None = None
    suggested_label: str | None = None
    color: str | None = None


class Material(_Base):
    color: str | None = None
    finish: str | None = None
    texture: str | None = None


class LayoutObject(_Base):
    id: str = Field(default_factory=lambda: new_id("obj"))
    level: str = "L0"
    library_id: str | None = None
    category: str = "other"
    label: str | None = None
    position: Vec2
    elevation: NonNeg = 0.0
    rotation: float = 0.0
    size: tuple[Positive, Positive, Positive]
    shape: Literal["box", "round"] = "box"
    seats: Annotated[int, Field(ge=0, le=1000)] = 0
    source: ElementSource = "drawn"
    confidence: float | None = None
    locked: bool = False
    group_id: str | None = None
    material: Material | None = None
    scan_block: ScanBlock | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)

    @field_validator("rotation")
    @classmethod
    def _rot(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("rotation must be finite")
        return normalize_angle(v)


class RouteEnd(_Base):
    kind: Literal["key_point", "zone", "category", "object"]
    ref: str


class RouteSpec(_Base):
    """A walking-distance metric, e.g. kitchen → every table (mean and max)."""

    id: str = Field(default_factory=lambda: new_id("route"))
    name: str
    source: RouteEnd
    target: RouteEnd


class ConstraintConfig(_Base):
    min_aisle: Annotated[float, Field(ge=0, le=10)] = 1.2
    door_clearance: Annotated[float, Field(ge=0, le=10)] = 1.0
    exit_clearance: Annotated[float, Field(ge=0, le=10)] = 1.5
    wheelchair_width: Annotated[float, Field(ge=0.6, le=3)] = 0.9
    min_accessible_share: Annotated[float, Field(ge=0, le=1)] = 0.05
    max_capacity: Annotated[int, Field(ge=1)] | None = None
    occupant_load_m2: Annotated[float, Field(gt=0, le=100)] | None = None
    enforce_occupant_load: bool = False
    max_exit_distance: Annotated[float, Field(gt=0, le=500)] | None = 45.0
    check_collisions: bool = True
    touch_tolerance: Annotated[float, Field(ge=0, le=0.5)] = 0.05
    enabled: dict[str, bool] = Field(default_factory=dict)  # per-rule switch, e.g. {"aisle": False}


class Underlay(_Base):
    """A floor-plan image placed under the plan (DT-FR-07)."""

    uri: str
    width_px: int
    height_px: int
    # pixel (u, v) → plan (x, y): [a, b, c, d, e, f] with x = a*u + b*v + c, y = d*u + e*v + f
    transform: tuple[float, float, float, float, float, float]
    opacity: Annotated[float, Field(ge=0, le=1)] = 0.5
    visible: bool = True


class Materials(_Base):
    floor: str = "#d9d4cc"
    walls: str = "#f2f0eb"
    ceiling: str = "#ffffff"


class Layout(_Base):
    schema_version: int = SCHEMA_VERSION
    units: Literal["m"] = "m"
    space_type: SpaceType = "other"
    levels: list[Level] = Field(default_factory=lambda: [Level()])
    rooms: list[Room] = Field(default_factory=list)
    walls: list[Wall] = Field(default_factory=list)
    openings: list[Opening] = Field(default_factory=list)
    columns: list[Column] = Field(default_factory=list)
    stairs: list[Stair] = Field(default_factory=list)
    zones: list[Zone] = Field(default_factory=list)
    key_points: list[KeyPoint] = Field(default_factory=list)
    objects: list[LayoutObject] = Field(default_factory=list)
    routes: list[RouteSpec] = Field(default_factory=list)
    constraints: ConstraintConfig = Field(default_factory=ConstraintConfig)
    materials: Materials = Field(default_factory=Materials)
    underlay: Underlay | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _integrity(self) -> "Layout":
        if len(self.objects) > MAX_OBJECTS:
            raise ValueError(f"too many objects ({len(self.objects)} > {MAX_OBJECTS})")
        if len(self.walls) > MAX_WALLS:
            raise ValueError(f"too many walls ({len(self.walls)} > {MAX_WALLS})")
        if not self.levels:
            raise ValueError("a layout needs at least one level")
        seen: set[str] = set()
        for coll in (self.levels, self.rooms, self.walls, self.openings, self.columns, self.stairs, self.zones,
                     self.key_points, self.objects, self.routes):
            for el in coll:
                if el.id in seen:
                    raise ValueError(f"duplicate element id '{el.id}'")
                seen.add(el.id)
        level_ids = {lv.id for lv in self.levels}
        for coll in (self.rooms, self.walls, self.columns, self.stairs, self.zones, self.key_points, self.objects):
            for el in coll:
                if el.level not in level_ids:
                    raise ValueError(f"element '{el.id}' references unknown level '{el.level}'")
        walls = {w.id: w for w in self.walls}
        for op in self.openings:
            w = walls.get(op.wall_id)
            if w is None:
                raise ValueError(f"opening '{op.id}' references unknown wall '{op.wall_id}'")
            if op.width > w.length + 1e-6:
                raise ValueError(f"opening '{op.id}' ({op.width:.2f} m) is wider than its wall ({w.length:.2f} m)")
        return self

    # -- helpers -----------------------------------------------------------------------------------
    def level(self, level_id: str) -> Level:
        for lv in self.levels:
            if lv.id == level_id:
                return lv
        raise KeyError(level_id)

    def wall_map(self) -> dict[str, Wall]:
        return {w.id: w for w in self.walls}

    def object_map(self) -> dict[str, LayoutObject]:
        return {o.id: o for o in self.objects}

    def for_level(self, level_id: str) -> "Layout":
        """A shallow copy containing only one level's elements (geometry is evaluated per level)."""
        walls = [w for w in self.walls if w.level == level_id]
        wall_ids = {w.id for w in walls}
        return self.model_copy(update={
            "levels": [self.level(level_id)],
            "rooms": [r for r in self.rooms if r.level == level_id],
            "walls": walls,
            "openings": [o for o in self.openings if o.wall_id in wall_ids],
            "columns": [c for c in self.columns if c.level == level_id],
            "stairs": [s for s in self.stairs if s.level == level_id],
            "zones": [z for z in self.zones if z.level == level_id],
            "key_points": [k for k in self.key_points if k.level == level_id],
            "objects": [o for o in self.objects if o.level == level_id],
        })


DEFAULT_CONSTRAINTS: dict[str, dict[str, Any]] = {
    "cafe": {"min_aisle": 0.9, "door_clearance": 1.0, "exit_clearance": 1.2, "occupant_load_m2": 1.4},
    "restaurant": {"min_aisle": 0.9, "door_clearance": 1.0, "exit_clearance": 1.2, "occupant_load_m2": 1.4},
    "retail": {"min_aisle": 1.2, "door_clearance": 1.2, "exit_clearance": 1.5, "occupant_load_m2": 2.8},
    "warehouse": {"min_aisle": 2.4, "door_clearance": 1.2, "exit_clearance": 1.5, "occupant_load_m2": 46.0,
                  "max_exit_distance": 60.0},
    "event": {"min_aisle": 1.2, "door_clearance": 1.2, "exit_clearance": 1.8, "occupant_load_m2": 1.4},
    "office": {"min_aisle": 1.0, "door_clearance": 1.0, "exit_clearance": 1.2, "occupant_load_m2": 9.3},
    "lobby": {"min_aisle": 1.5, "door_clearance": 1.2, "exit_clearance": 1.5, "occupant_load_m2": 1.4},
    "showroom": {"min_aisle": 1.5, "door_clearance": 1.2, "exit_clearance": 1.5, "occupant_load_m2": 2.8},
    "other": {},
}


def default_constraints(space_type: str) -> ConstraintConfig:
    return ConstraintConfig(**DEFAULT_CONSTRAINTS.get(space_type, {}))


def empty_layout(space_type: str = "other") -> Layout:
    return Layout(space_type=space_type, constraints=default_constraints(space_type))  # type: ignore[arg-type]
