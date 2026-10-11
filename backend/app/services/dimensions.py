"""Dimension report (DT-FR-14): room length/width/height, floor area, door widths and every object's size,
each with a confidence; values below the threshold are marked "verify"."""
from __future__ import annotations

import math
from typing import Any

import shapely
from shapely.geometry import Polygon

from ..schemas.layout import Layout

VERIFY_BELOW = 0.7

# How much a dimension can be trusted, by where the metric scale came from (see PRD accuracy goals:
# ±2 % with a reference distance, ±5 % fully automatic). "model" is a metric depth network (single-photo estimates),
# "prior" the camera-height prior used for photo sets and plain videos (people hold phones at 1.2–1.5 m).
SCALE_CONFIDENCE = {
    "reference_distance": 0.95, "aruco": 0.93, "lidar": 0.92, "device_poses": 0.85, "floorplan": 0.9,
    "manual": 0.98, "model": 0.7, "prior": 0.6, "unknown": 0.6,
}
EXPECTED_ERROR = {
    "reference_distance": 0.02, "aruco": 0.02, "lidar": 0.02, "device_poses": 0.04, "floorplan": 0.02,
    "manual": 0.01, "model": 0.05, "prior": 0.1, "unknown": 0.08,
}


def _obb(poly: Polygon) -> tuple[float, float, float]:
    rect = shapely.minimum_rotated_rectangle(poly)
    xs = list(rect.exterior.coords)
    e1 = math.dist(xs[0], xs[1])
    e2 = math.dist(xs[1], xs[2])
    ang = math.atan2(xs[1][1] - xs[0][1], xs[1][0] - xs[0][0])
    return max(e1, e2), min(e1, e2), ang


def dimension_report(layout: Layout, *, scale_source: str = "manual", geometry_confidence: float = 1.0,
                     object_confidence: dict[str, float] | None = None) -> dict[str, Any]:
    base = SCALE_CONFIDENCE.get(scale_source, 0.6) * max(0.0, min(1.0, geometry_confidence))
    err = EXPECTED_ERROR.get(scale_source, 0.08)
    object_confidence = object_confidence or {}

    def val(value: float, conf: float, unit: str = "m", **extra) -> dict[str, Any]:
        conf = round(max(0.0, min(1.0, conf)), 3)
        tol = abs(value) * err if unit != "m²" else abs(value) * 2 * err
        return {"value": round(value, 3), "unit": unit, "confidence": conf, "verify": conf < VERIFY_BELOW,
                "tolerance": round(tol, 3), **extra}

    rooms = []
    for r in layout.rooms:
        poly = Polygon(r.polygon)
        if not poly.is_valid or poly.area <= 0:
            continue
        length, width, _ = _obb(poly)
        rconf = base * (r.confidence if r.confidence is not None else 1.0)
        lv = next((lv for lv in layout.levels if lv.id == r.level), layout.levels[0])
        height = r.ceiling_height or lv.height
        rooms.append({
            "id": r.id, "name": r.name, "level": r.level,
            "length": val(length, rconf), "width": val(width, rconf),
            "height": val(height, rconf * (1.0 if r.ceiling_height else 0.8)),
            "floor_area": val(poly.area, rconf, "m²"),
            "perimeter": val(poly.length, rconf),
        })
    wmap = layout.wall_map()
    doors = []
    for op in layout.openings:
        w = wmap.get(op.wall_id)
        if w is None:
            continue
        conf = base * (op.confidence if op.confidence is not None else 1.0)
        doors.append({"id": op.id, "kind": op.kind, "is_exit": op.is_exit, "width": val(op.width, conf),
                      "height": val(op.height, conf * 0.9)})
    walls = []
    for w in layout.walls:
        conf = base * (w.confidence if w.confidence is not None else 1.0)
        walls.append({"id": w.id, "length": val(w.length, conf), "thickness": val(w.thickness, conf * 0.8),
                      "height": val(w.height, conf * 0.9)})
    objects = []
    for o in layout.objects:
        oc = object_confidence.get(o.id, o.confidence if o.confidence is not None else 1.0)
        conf = base * oc
        objects.append({
            "id": o.id, "category": o.category, "label": o.label, "library_id": o.library_id, "source": o.source,
            "width": val(o.size[0], conf), "depth": val(o.size[1], conf), "height": val(o.size[2], conf),
        })
    total_area = sum(r["floor_area"]["value"] for r in rooms)
    return {
        "scale_source": scale_source,
        "expected_error": err,
        "verify_threshold": VERIFY_BELOW,
        "rooms": rooms,
        "walls": walls,
        "openings": doors,
        "objects": objects,
        "total_floor_area": val(total_area, base, "m²") if rooms else None,
        "needs_verification": sum(1 for r in rooms for k in ("length", "width", "height") if r[k]["verify"])
        + sum(1 for d in doors if d["width"]["verify"])
        + sum(1 for o in objects if o["width"]["verify"]),
    }
