"""Array tool (DT-FR-32): place N copies of an object in a grid, along a line or on an arc.

``spacing`` is the clear gap between neighbouring footprints when ``spacing_mode == "gap"`` (what planners
mean by "12 tables, 1.5 m apart") or the centre-to-centre pitch when ``spacing_mode == "center"``.
"""
from __future__ import annotations

import math
from typing import Literal

from ..schemas.layout import LayoutObject, new_id

MAX_ARRAY = 1000


def _copy(template: LayoutObject, x: float, y: float, rotation: float, group: str) -> LayoutObject:
    return template.model_copy(update={
        "id": new_id("obj"), "position": (round(x, 4), round(y, 4)), "rotation": rotation, "group_id": group,
        "source": "drawn" if template.source == "detected" else template.source, "confidence": None,
    }, deep=True)


def _pitch(extent: float, spacing: float, mode: str) -> float:
    return extent + spacing if mode == "gap" else spacing


def array_grid(template: LayoutObject, rows: int, cols: int, spacing_x: float, spacing_y: float,
               origin: tuple[float, float] | None = None, rotation: float | None = None,
               spacing_mode: Literal["gap", "center"] = "gap", count: int | None = None) -> list[LayoutObject]:
    """Grid laid out in the template's local frame starting at ``origin`` (first item's centre).

    ``count`` lets callers ask for e.g. 12 items in a 4-column grid; the last row is filled left to right.
    """
    if rows < 1 or cols < 1:
        raise ValueError("rows and cols must be >= 1")
    n = min(count if count is not None else rows * cols, rows * cols)
    if n > MAX_ARRAY:
        raise ValueError(f"array too large ({n} > {MAX_ARRAY})")
    rot = template.rotation if rotation is None else rotation
    ox, oy = origin if origin is not None else template.position
    w, d, _ = template.size
    px, py = _pitch(w, spacing_x, spacing_mode), _pitch(d, spacing_y, spacing_mode)
    if px <= 0 or py <= 0:
        raise ValueError("spacing produces a non-positive pitch")
    cos_r, sin_r = math.cos(rot), math.sin(rot)
    group = new_id("grp")
    out: list[LayoutObject] = []
    for k in range(n):
        i, j = divmod(k, cols)
        lx, ly = j * px, i * py
        out.append(_copy(template, ox + lx * cos_r - ly * sin_r, oy + lx * sin_r + ly * cos_r, rot, group))
    return out


def array_line(template: LayoutObject, count: int, start: tuple[float, float], direction: float, spacing: float,
               spacing_mode: Literal["gap", "center"] = "gap", rotation: float | None = None) -> list[LayoutObject]:
    if count < 1 or count > MAX_ARRAY:
        raise ValueError("count must be between 1 and %d" % MAX_ARRAY)
    rot = template.rotation if rotation is None else rotation
    # footprint extent along the line direction
    w, d, _ = template.size
    rel = direction - rot
    extent = abs(w * math.cos(rel)) + abs(d * math.sin(rel))
    pitch = _pitch(extent, spacing, spacing_mode)
    group = new_id("grp")
    return [_copy(template, start[0] + k * pitch * math.cos(direction), start[1] + k * pitch * math.sin(direction),
                  rot, group) for k in range(count)]


def array_arc(template: LayoutObject, count: int, center: tuple[float, float], radius: float,
              start_angle: float, end_angle: float, face_center: bool = True) -> list[LayoutObject]:
    """``count`` items evenly spread from ``start_angle`` to ``end_angle`` (radians, inclusive).

    A full circle (|end − start| ≈ 2π) does not duplicate the first position. With ``face_center`` each item's
    local −y axis points at the centre (chairs/tables facing a stage).
    """
    if count < 1 or count > MAX_ARRAY:
        raise ValueError("count must be between 1 and %d" % MAX_ARRAY)
    if radius <= 0:
        raise ValueError("radius must be positive")
    sweep = end_angle - start_angle
    full = abs(abs(sweep) - 2 * math.pi) < 1e-3
    steps = count if full else max(count - 1, 1)
    group = new_id("grp")
    out = []
    for k in range(count):
        a = start_angle + sweep * (k / steps if count > 1 else 0.0)
        x, y = center[0] + radius * math.cos(a), center[1] + radius * math.sin(a)
        rot = (a + math.pi / 2) if face_center else template.rotation
        out.append(_copy(template, x, y, rot, group))
    return out


def arc_radius_for_gap(template: LayoutObject, count: int, sweep: float, gap: float) -> float:
    """Radius so neighbouring items on an arc keep ``gap`` metres between footprints (chord approximation)."""
    if count < 2:
        return max(template.size[0], template.size[1])
    steps = count if abs(abs(sweep) - 2 * math.pi) < 1e-3 else count - 1
    chord = template.size[0] + gap
    dtheta = abs(sweep) / steps
    return chord / (2 * math.sin(dtheta / 2)) if dtheta > 1e-6 else chord
