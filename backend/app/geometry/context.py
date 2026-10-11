"""Shared, lazily computed geometry for evaluating one level of a layout."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import cached_property

import numpy as np
from shapely.geometry import Point
from shapely.ops import unary_union
from shapely.geometry.base import BaseGeometry
from shapely.strtree import STRtree

from ..library.catalog import category_props
from ..schemas.layout import Layout, LayoutObject
from .navigation import NavGrid, geometry_distance
from .shapes import PlanGeometry, entrances, exits, opening_polygon, plan_geometry, polygon_from_coords

PERSON_RADIUS = 0.25
# Accessible doors need >= 0.80 m clear width while routes need the full wheelchair width. Doors that wide get a
# clearance bonus large enough to absorb the grid's ±half-cell quantisation; narrower doors get none, so they
# block wheelchair routes but not walking.
MIN_ACCESSIBLE_DOOR = 0.80
DOOR_BONUS = 0.10


@dataclass
class EvalContext:
    layout: Layout
    level_id: str
    resolution: float = 0.1
    _fields: dict[tuple, np.ndarray] = field(default_factory=dict, repr=False)

    @cached_property
    def geo(self) -> PlanGeometry:
        return plan_geometry(self.layout, self.level_id)

    @property
    def lay(self) -> Layout:
        return self.geo.layout

    @cached_property
    def grid(self) -> NavGrid:
        # The bonus covers the doorway and the zone just beyond each face where the jambs still pinch clearance,
        # so a door with ≥ 0.80 m clear width passes a 0.90 m wheelchair route.
        wmap = self.lay.wall_map()
        zones = [opening_polygon(op, wmap[op.wall_id], eps=0.5) for op in self.lay.openings
                 if op.kind in ("door", "opening") and op.wall_id in wmap and op.width >= MIN_ACCESSIBLE_DOOR]
        bonus = [(unary_union(zones), DOOR_BONUS)] if zones else None
        return NavGrid.from_geometry(self.geo.walkable, self.resolution, bonus_regions=bonus)

    @cached_property
    def objects(self) -> list[LayoutObject]:
        return list(self.lay.objects)

    @cached_property
    def solid_objects(self) -> list[LayoutObject]:
        return [o for o in self.objects if not category_props(o.category).overlay]

    @cached_property
    def solid_tree(self) -> STRtree:
        return STRtree([self.geo.footprints[o.id] for o in self.solid_objects])

    def footprint(self, o: LayoutObject):
        return self.geo.footprints[o.id]

    # -- distance fields ---------------------------------------------------------------------------------
    def field_from_points(self, key: str, points: list[tuple[float, float]], radius: float,
                          snap: float = 2.0) -> np.ndarray:
        k = (key, round(radius, 3))
        if k not in self._fields:
            cells = [c for c in (self.grid.nearest_passable(x, y, radius, snap) for x, y in points) if c is not None]
            self._fields[k] = self.grid.distance_field(cells, radius)
        return self._fields[k]

    def field_from_geometries(self, key: str, geoms: list[BaseGeometry], radius: float,
                              within: float = 0.6) -> np.ndarray:
        k = (key, round(radius, 3))
        if k not in self._fields:
            cells: list[tuple[int, int]] = []
            for g in geoms:
                if isinstance(g, Point):
                    c = self.grid.nearest_passable(g.x, g.y, radius, 2.0)
                    if c is not None:
                        cells.append(c)
                else:
                    cells.extend(self.grid.cells_near(g, radius, within + radius))
            self._fields[k] = self.grid.distance_field(cells, radius)
        return self._fields[k]

    @cached_property
    def entrance_points(self) -> list[tuple[str, tuple[float, float]]]:
        return entrances(self.lay)

    def _gap_cells(self, opening_id: str, radius: float) -> list[tuple[int, int]]:
        """Passable cells inside a door gap: a route through a door starts in the doorway itself, so a door
        narrower than the agent, or one blocked from the inside, gives no route."""
        op = next((o for o in self.lay.openings if o.id == opening_id), None)
        if op is None:
            return []
        gap = opening_polygon(op, self.lay.wall_map()[op.wall_id])
        return self.grid.cells_near(gap, radius, 0.0)

    def entrance_field(self, radius: float = PERSON_RADIUS) -> np.ndarray:
        k = ("entrance", round(radius, 3))
        if k not in self._fields:
            opening_ids = {o.id for o in self.lay.openings}
            cells: list[tuple[int, int]] = []
            for eid, (x, y) in self.entrance_points:
                if eid in opening_ids:
                    cells += self._gap_cells(eid, radius)
                else:  # a key point marked "entrance"
                    c = self.grid.nearest_passable(x, y, radius, 0.75)
                    if c is not None:
                        cells.append(c)
            self._fields[k] = self.grid.distance_field(cells, radius)
        return self._fields[k]

    @cached_property
    def exit_list(self):
        return exits(self.lay)

    def exit_field(self, radius: float = PERSON_RADIUS, exit_id: str | None = None) -> np.ndarray:
        k = (f"exit:{exit_id or '*'}", round(radius, 3))
        if k not in self._fields:
            cells: list[tuple[int, int]] = []
            for op, _ in self.exit_list:
                if exit_id is None or op.id == exit_id:
                    cells += self._gap_cells(op.id, radius)
            self._fields[k] = self.grid.distance_field(cells, radius)
        return self._fields[k]

    def distance_to(self, field_: np.ndarray, geom: BaseGeometry, radius: float = PERSON_RADIUS) -> float:
        return geometry_distance(field_, self.grid, geom, radius)

    # -- element lookup for routes --------------------------------------------------------------------
    def resolve(self, kind: str, ref: str) -> list[tuple[str, BaseGeometry]]:
        lay = self.lay
        if kind == "key_point":
            hits = [k for k in lay.key_points if k.id == ref or k.kind == ref.removeprefix("kind:")]
            if hits:
                return [(k.id, Point(k.position)) for k in hits]
            if ref.removeprefix("kind:") == "entrance":
                return [(i, Point(p)) for i, p in self.entrance_points]
            return []
        if kind == "zone":
            return [(z.id, polygon_from_coords(z.polygon)) for z in lay.zones
                    if z.id == ref or z.kind == ref.removeprefix("kind:")]
        if kind == "category":
            cat = ref.removeprefix("kind:")
            out = [(o.id, self.footprint(o)) for o in self.objects if o.category == cat]
            if cat == "counter" and not out:
                out = [(o.id, self.footprint(o)) for o in self.objects if category_props(o.category).service_point]
            return out
        if kind == "object":
            return [(o.id, self.footprint(o)) for o in self.objects if o.id == ref]
        return []


def fmt_m(v: float) -> str:
    return "∞" if not math.isfinite(v) else f"{v:.2f} m"
