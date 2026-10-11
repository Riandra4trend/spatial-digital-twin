"""Simulation geometry: every place agents walk between, built once per scenario in the parent process.

The builder reads the layout through the shared geometry stack (``EvalContext`` / ``NavGrid``, person radius
0.25 m) and reduces it to plain, picklable data for the worker processes:

* **nodes** — entrances, departure points (customers leave the way they came in), fire/emergency exits (only for
  the evacuation check), service stations (where a customer stands while being served), queue slots, seat groups
  (a table with its chairs, a sofa, a bar row), shelf faces / rack pick locations, the kitchen pass, the packing
  depot and standing areas;
* **walking distances** between nodes: metres along the shortest walkable path (Dijkstra on the 16-connected
  navigation grid, so walls, furniture and doors are respected);
* **polylines** of those paths (simplified to 10 cm) to place walking people on the density grid;
* **queue slots** 0.6 m apart: first a line snaking through the marked queue zone next to the service point (lanes
  0.9 m apart), then along the walking path toward the entrance or shop floor (where real queues spill over), then
  a spill-over area around the end of the line; plus small standing areas where customers are served and, for
  pickup counters, a waiting area;
* the **0.5 m density grid** with the walkable floor area of each cell and the cells near doors.

Which service points a template needs is described with :class:`StationRequest` (e.g. "order" = a counter tagged
cashier, else any counter). An object's role comes from ``attributes.sim_role``, its library tags
(cashier, registration, packing, buffet, kitchen, reception) or its category (checkout, self-checkout kiosk,
counter).
"""
from __future__ import annotations

import math
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
import shapely
from scipy.sparse.csgraph import dijkstra
from shapely import affinity
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from ..geometry.context import PERSON_RADIUS, EvalContext
from ..geometry.navigation import NavGrid
from ..geometry.shapes import opening_approach_points, polygon_from_coords, seat_positions
from ..library.catalog import category_props, get_item
from ..schemas.layout import Layout, LayoutObject
from .crowd import CELL_M, DensityGrid
from .schemas import ScenarioValidationError

SLOT_SPACING = 0.6          # metres between people standing in line
LANE_SPACING = 0.9          # metres between parallel lines (lanes) inside a queue zone
SPILL_SPACING = 0.75        # metres between people crowding the end of a queue that outgrew its line
SPOT_SPACING = 0.9          # metres between people waiting in a waiting area (e.g. at the pickup counter)
SPOT_RADIUS_M = 2.0         # waiting area around a pickup point
MAX_QUEUE_SLOTS = 40
MAX_SPOTS = 24
MAX_STANDING_SPOTS = 400
MAX_LOCATIONS = 150         # shelf faces / pick locations beyond this are merged with their neighbours
KNN_LOCATION_PATHS = 30     # polylines kept between each location and its nearest locations
APPROACH_WITHIN = 0.9       # metres from a footprint where a person can stand to use it
KP_ASSOC_DIST = 1.5         # a key point within this distance of a service object marks its customer side
ZONE_ASSOC_DIST = 3.0       # a queue zone within this distance of a service point belongs to it
PATH_SIMPLIFY_M = 0.1
TARGET_NAV_CELLS = 150_000  # very large plans use a coarser navigation grid

ROLE_TAGS = ("cashier", "registration", "packing", "buffet", "kitchen", "reception")
# Key points that stand in for a service point when the layout has no matching object.
KP_ROLE = {"counter": "cashier", "checkout": "checkout", "registration": "registration", "packing": "packing",
           "bar": "bar", "buffet": "buffet", "dock": "dock"}
# Key points that mark the customer side of a nearby object ("Order point" in front of the till). Checkout and
# packing key points usually mark an area, not where the customer stands, so they are not used this way.
KP_COMPATIBLE = {
    "counter": ("cashier", "counter", "bar", "checkout"),
    "registration": ("registration", "reception", "counter"),
    "bar": ("bar", "counter", "cashier"),
    "buffet": ("buffet", "counter"),
}
BROWSE_CATEGORIES = ("shelf", "rack", "fridge", "display")
PICK_CATEGORIES = ("rack", "shelf")
STANDING_ZONES = ("standing", "dance_floor", "waiting")


def object_role(o: LayoutObject) -> str | None:
    """Service role of an object: ``attributes.sim_role`` > library/object tags > category."""
    attrs = o.attributes or {}
    explicit = attrs.get("sim_role")
    if isinstance(explicit, str) and explicit:
        return explicit
    item = get_item(o.library_id)
    tags = list(item.tags) if item else []
    extra = attrs.get("tags")
    if isinstance(extra, (list, tuple)):
        tags += [str(t) for t in extra]
    for tag in ROLE_TAGS:
        if tag in tags:
            return tag
    if o.category == "checkout":
        if attrs.get("self_service") or (item is not None and item.model == "kiosk") or "self" in (o.library_id or ""):
            return "self_checkout"
        return "checkout"
    if category_props(o.category).service_point:
        return "bar" if item is not None and item.id == "cafe.bar_counter" else "counter"
    return None


@dataclass(frozen=True)
class StationRequest:
    """A kind of service point a template needs. ``roles`` are tried in order; the first role present wins."""

    name: str
    roles: tuple[str, ...]
    label: str
    queue: bool = False          # generate queue slots
    waiting_area: bool = False   # generate waiting spots around it (unordered crowd)
    bank: bool = False           # all matching objects form one station with one shared queue
    required_message: str | None = None


@dataclass(frozen=True)
class GeometryOptions:
    """What a template needs from the layout.

    ``approach_from``: customers reach service points from the entrance (café, event) or from the shelves/racks
    (retail checkouts, packing) — decides which side of a counter is the customer side.
    ``queue_feed``: queues longer than the marked queue zone continue along the walking path toward the entrance
    (café, event) or toward the middle of the shop floor (retail).
    """

    stations: tuple[StationRequest, ...] = ()
    approach_from: Literal["entrance", "interior"] = "entrance"
    queue_feed: Literal["entrance", "interior"] = "entrance"
    seats: bool = False
    locations: Literal["none", "browse", "pick"] = "none"
    standing: bool = False
    kitchen: bool = False
    depot: bool = False
    max_queue_slots: int = MAX_QUEUE_SLOTS


@dataclass
class Station:
    """A service point. Customers queue at ``slots`` (node ids, head first) and are served at ``node`` (standing at
    ``service_spots``); ``spots`` are positions of a waiting area around it (e.g. the café pickup counter);
    ``servers`` is the number of desks/tills in a bank."""

    id: str
    name: str
    role: str
    label: str
    node: int
    servers: int = 1
    object_ids: list[str] = field(default_factory=list)
    slots: list[int] = field(default_factory=list)
    spots: list[tuple[float, float]] = field(default_factory=list)
    service_spots: list[tuple[float, float]] = field(default_factory=list)


@dataclass
class SeatGroup:
    """Seats a group can occupy together (a table set, a table with its loose chairs, a sofa, a bar row)."""

    id: str
    label: str
    kind: str
    capacity: int
    node: int
    seats: list[tuple[float, float]]


@dataclass
class Location:
    """A shelf face or rack side people walk to; ``faces`` pick faces (weights for random choice). People
    browsing or picking stand at one of the ``spots`` spread along the face (0.9 m apart)."""

    id: str
    label: str
    node: int
    faces: int
    object_id: str
    category: str
    spots: list[tuple[float, float]] = field(default_factory=list)


@dataclass
class ExitInfo:
    node: int
    width: float
    label: str
    is_entrance: bool


@dataclass
class SimGeometry:
    level_id: str
    node_ids: list[str]
    node_kinds: list[str]
    node_labels: list[str]
    node_pos: list[tuple[float, float]]
    node_cell: list[int]                     # density-grid cell of each node
    dist: np.ndarray                         # metres, N × N
    paths: dict[tuple[int, int], tuple[tuple[float, float], ...]]  # (a, b) with a < b, polyline from a to b
    entrances: list[int]
    departures: list[int]
    exits: list[ExitInfo]
    stations: list[Station]
    seat_groups: list[SeatGroup]
    locations: list[Location]
    kitchen: int | None
    depot: int | None
    standing_node: int | None
    standing_spots: list[tuple[float, float]]
    density: DensityGrid
    landmarks: list[tuple[float, float, str]]
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def n_nodes(self) -> int:
        return len(self.node_ids)

    def stations_named(self, name: str) -> list[Station]:
        return [s for s in self.stations if s.name == name]

    def station(self, name: str) -> Station | None:
        found = self.stations_named(name)
        return found[0] if found else None

    def path(self, a: int, b: int) -> tuple[tuple[float, float], ...]:
        """Polyline from node ``a`` to node ``b`` (a straight line when no path was stored)."""
        if a == b:
            return (self.node_pos[a],)
        if a < b:
            p = self.paths.get((a, b))
            return p if p is not None else (self.node_pos[a], self.node_pos[b])
        p = self.paths.get((b, a))
        return tuple(reversed(p)) if p is not None else (self.node_pos[a], self.node_pos[b])

    def summary(self) -> dict[str, Any]:
        return dict(self.stats)


# --------------------------------------------------------------------------------------------------------------
# Shortest-path trees
# --------------------------------------------------------------------------------------------------------------
class _Router:
    """Dijkstra trees on the navigation grid (a few cached at a time) with path extraction."""

    CACHE = 16

    def __init__(self, grid: NavGrid, radius: float):
        self.grid = grid
        self.radius = radius
        self.passable = grid.passable(radius)
        self.ny, self.nx = grid.shape
        self._trees: OrderedDict[int, tuple[np.ndarray, np.ndarray | None]] = OrderedDict()
        try:
            # NavGrid has no public predecessor API; its cached lattice graph gives exact shortest-path trees.
            # The lattice stores each edge once (undirected); symmetrising it once lets every Dijkstra run as a
            # directed search without scipy converting the matrix on each call.
            graph, self.index, self.gnodes = grid._graph(radius)  # noqa: SLF001
            self.graph = (graph + graph.T).tocsr()
            self.fast = True
        except Exception:  # pragma: no cover - fallback if the private API changes
            self.fast = False

    def flat(self, cell: tuple[int, int]) -> int:
        return cell[0] * self.nx + cell[1]

    def tree(self, cell: tuple[int, int]) -> tuple[np.ndarray, np.ndarray | None]:
        """(distance to every grid cell [flat], predecessor of every graph node or ``None``)."""
        key = self.flat(cell)
        hit = self._trees.get(key)
        if hit is not None:
            self._trees.move_to_end(key)
            return hit
        if self.fast and self.index[cell] >= 0:
            dist, pred = dijkstra(self.graph, directed=True, indices=int(self.index[cell]),
                                  return_predecessors=True)
            fld = np.full(self.ny * self.nx, np.inf)
            fld[self.gnodes] = dist
            out: tuple[np.ndarray, np.ndarray | None] = (fld, pred.astype(np.int32))
        else:
            out = (self.grid.distance_field([cell], self.radius).ravel(), None)
        self._trees[key] = out
        if len(self._trees) > self.CACHE:
            self._trees.popitem(last=False)
        return out

    def field(self, cell: tuple[int, int]) -> np.ndarray:
        return self.tree(cell)[0]

    def cell_chain(self, src: tuple[int, int], dst: tuple[int, int], pred_list: list[int] | None = None
                   ) -> list[int] | None:
        """Flat cell ids from ``src`` to ``dst`` along the shortest path."""
        fld, pred = self.tree(src)
        d_flat, s_flat = self.flat(dst), self.flat(src)
        if not math.isfinite(fld[d_flat]):
            return None
        if d_flat == s_flat:
            return [s_flat]
        if pred is not None:
            pl = pred_list if pred_list is not None else pred.tolist()
            k = int(self.index[dst])
            s = int(self.index[src])
            chain = [k]
            for _ in range(len(pl)):
                k = pl[k]
                if k < 0:
                    return None
                chain.append(k)
                if k == s:
                    break
            return self.gnodes[np.asarray(chain[::-1], dtype=np.int64)].tolist()
        return self._descent(fld, s_flat, d_flat)

    def _descent(self, fld: np.ndarray, s_flat: int, d_flat: int) -> list[int] | None:
        r, c = divmod(d_flat, self.nx)
        out = [d_flat]
        f2 = fld.reshape(self.ny, self.nx)
        for _ in range(self.ny * self.nx):
            if r * self.nx + c == s_flat:
                return out[::-1]
            best, bv = None, f2[r, c]
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    rr, cc = r + dr, c + dc
                    if (dr or dc) and 0 <= rr < self.ny and 0 <= cc < self.nx and self.passable[rr, cc] \
                            and f2[rr, cc] < bv:
                        best, bv = (rr, cc), f2[rr, cc]
            if best is None:
                return None
            r, c = best
            out.append(r * self.nx + c)
        return None

    def xy(self, flat_cells: list[int]) -> np.ndarray:
        arr = np.asarray(flat_cells, dtype=np.int64)
        rr, cc = np.divmod(arr, self.nx)
        res = self.grid.resolution
        ox, oy = self.grid.origin
        return np.column_stack([ox + (cc + 0.5) * res, oy + (rr + 0.5) * res])

    def polylines(self, src: tuple[int, int], dsts: list[tuple[int, int]],
                  tol: float = PATH_SIMPLIFY_M) -> list[tuple[tuple[float, float], ...] | None]:
        """Simplified polylines from ``src`` to each of ``dsts`` (``None`` when unreachable)."""
        pred = self.tree(src)[1]
        pred_list = pred.tolist() if pred is not None else None
        chains = [self.cell_chain(src, d, pred_list) for d in dsts]
        out: list[tuple[tuple[float, float], ...] | None] = [None] * len(dsts)
        coords, idx, which = [], [], []
        for i, ch in enumerate(chains):
            if ch is None:
                continue
            pts = self.xy(ch)
            if len(pts) == 1:
                pts = np.vstack([pts, pts])
            coords.append(pts)
            idx.append(np.full(len(pts), len(which)))
            which.append(i)
        if not which:
            return out
        lines = shapely.linestrings(np.vstack(coords), indices=np.concatenate(idx))
        simple = shapely.simplify(lines, tol)
        pts, owner = shapely.get_coordinates(simple, return_index=True)
        splits = np.flatnonzero(np.diff(owner)) + 1
        for k, seg in enumerate(np.split(pts, splits)):
            out[which[int(owner[splits[k - 1]] if k else owner[0])]] = tuple(
                (round(float(x), 3), round(float(y), 3)) for x, y in seg)
        return out


# --------------------------------------------------------------------------------------------------------------
# Builder
# --------------------------------------------------------------------------------------------------------------
def _nav_resolution(walkable: BaseGeometry) -> float:
    if walkable.is_empty:
        return 0.1
    minx, miny, maxx, maxy = walkable.bounds
    area = max((maxx - minx) * (maxy - miny), 1.0)
    res = max(0.1, math.sqrt(area / TARGET_NAV_CELLS))
    return round(math.ceil(res * 100) / 100, 2)


def _lattice_uv(poly: BaseGeometry, spacing: float, margin: float, cross: float | None = None
                ) -> list[tuple[float, float, float, float]]:
    """Points covering a polygon as (x, y, u, v), aligned with its minimum rotated rectangle: ``spacing`` apart
    along the long side (u) and ``cross`` (default ``spacing``) apart across it (v)."""
    if poly.is_empty:
        return []
    mrr = poly.minimum_rotated_rectangle
    coords = list(mrr.exterior.coords) if hasattr(mrr, "exterior") else []
    angle = 0.0
    if len(coords) >= 4:
        (x0, y0), (x1, y1), (x2, y2) = coords[0], coords[1], coords[2]
        e0, e1 = math.hypot(x1 - x0, y1 - y0), math.hypot(x2 - x1, y2 - y1)
        angle = math.atan2(y1 - y0, x1 - x0) if e0 >= e1 else math.atan2(y2 - y1, x2 - x1)
    c = poly.centroid
    local = affinity.rotate(poly, -angle, origin=(c.x, c.y), use_radians=True)
    minx, miny, maxx, maxy = local.bounds
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    out = []
    for v in axis_steps(miny, maxy, cross if cross is not None else spacing, margin):
        for u in axis_steps(minx, maxx, spacing, margin):
            dx, dy = u - c.x, v - c.y
            x, y = c.x + dx * cos_a - dy * sin_a, c.y + dx * sin_a + dy * cos_a
            if poly.contains(Point(x, y)):
                out.append((x, y, u, v))
    if not out:
        p = poly.representative_point()
        out.append((p.x, p.y, 0.0, 0.0))
    return out


def _lattice(poly: BaseGeometry, spacing: float, margin: float, cross: float | None = None
             ) -> list[tuple[float, float]]:
    return [(x, y) for x, y, _, _ in _lattice_uv(poly, spacing, margin, cross)]


def _serpentine(points: list[tuple[float, float, Any]], head: int) -> list[Any]:
    """Order zone points (u, v, item) as a line: start at ``head``, run along its lane away from the near end,
    then snake back through the neighbouring lanes (further from the head first), like a stanchion queue."""
    lanes: dict[int, list[tuple[float, Any]]] = {}
    hu, hv, _ = points[head]
    for u, v, item in points:
        lanes.setdefault(int(round((v - hv) / LANE_SPACING)), []).append((u, item))
    for lane in lanes.values():
        lane.sort(key=lambda t: t[0])
    head_lane = lanes[0]
    us = [u for u, _ in head_lane]
    k = min(range(len(us)), key=lambda i: abs(us[i] - hu))
    forward = len(us) - 1 - k >= k  # run toward the side with more room
    first = head_lane[k:] if forward else head_lane[: k + 1][::-1]
    rest = head_lane[:k][::-1] if forward else head_lane[k + 1:]
    order = [item for _, item in first]
    above = sorted(k for k in lanes if k > 0)
    below = sorted((k for k in lanes if k < 0), reverse=True)
    for side in ((above, below) if len(above) >= len(below) else (below, above)):
        direction = not forward
        for key in side:
            lane = lanes[key] if direction else lanes[key][::-1]
            order += [item for _, item in lane]
            direction = not direction
    order += [item for _, item in rest]
    return order


def _offsets(radius: float, step: float) -> list[float]:
    """Symmetric offsets ``0, ±step, ±2·step, ...`` up to ``radius`` (always including 0)."""
    n = int(math.floor(radius / step + 1e-9))
    return [k * step for k in range(-n, n + 1)]


def axis_steps(lo: float, hi: float, step: float, margin: float) -> list[float]:
    """Evenly spaced positions ``step`` apart in ``[lo + margin, hi - margin]``, centred (at least the middle)."""
    span = hi - lo - 2 * margin
    if span < 0:
        return [(lo + hi) / 2]
    n = int(math.floor(span / step + 1e-9)) + 1
    start = lo + (hi - lo - (n - 1) * step) / 2
    return [start + i * step for i in range(n)]


class _Builder:
    def __init__(self, layout: Layout, options: GeometryOptions, level_id: str | None):
        self.t0 = time.perf_counter()
        level = level_id or layout.levels[0].id
        if level not in [lv.id for lv in layout.levels]:
            raise ScenarioValidationError([f"Level '{level}' does not exist in this layout."])
        self.level = level
        self.opt = options
        self.ctx = EvalContext(layout, level)
        self.ctx.resolution = _nav_resolution(self.ctx.geo.walkable)
        self.lay = self.ctx.lay
        self.grid = self.ctx.grid
        self.r = PERSON_RADIUS
        self.router = _Router(self.grid, self.r)
        self.warnings: list[str] = list(f"Floor plan: {w.replace('_', ' ')}" for w in self.ctx.geo.warnings)
        self.errors: list[str] = []
        self.ids: list[str] = []
        self.kinds: list[str] = []
        self.labels: list[str] = []
        self.cells: list[tuple[int, int]] = []
        self.is_source: list[bool] = []
        self._by_id: dict[str, int] = {}
        self.f_main: np.ndarray | None = None
        self.main_cell: tuple[int, int] | None = None

    # -- nodes ----------------------------------------------------------------------------------------------
    def add_node(self, nid: str, kind: str, cell: tuple[int, int], label: str, source: bool = True) -> int:
        if nid in self._by_id:
            return self._by_id[nid]
        self._by_id[nid] = len(self.ids)
        self.ids.append(nid)
        self.kinds.append(kind)
        self.labels.append(label)
        self.cells.append(cell)
        self.is_source.append(source)
        return len(self.ids) - 1

    def xy(self, cell: tuple[int, int]) -> tuple[float, float]:
        x, y = self.grid.to_xy(*cell)
        return (round(x, 3), round(y, 3))

    def reachable(self, cell: tuple[int, int] | None) -> bool:
        return cell is not None and self.f_main is not None and math.isfinite(self.f_main[self.router.flat(cell)])

    def snap(self, x: float, y: float, max_dist: float = 1.5) -> tuple[int, int] | None:
        cell = self.grid.nearest_passable(x, y, self.r, max_dist)
        return cell if self.reachable(cell) else None

    def approach(self, geom: BaseGeometry, fld: np.ndarray) -> tuple[int, int] | None:
        """Where a person stands to use an object: the reachable cell next to it that is best on ``fld``."""
        cells = self.grid.cells_near(geom, self.r, APPROACH_WITHIN)
        best, best_v = None, math.inf
        for cell in cells:
            k = self.router.flat(cell)
            if not math.isfinite(self.f_main[k]):  # type: ignore[index]
                continue
            v = fld[k]
            if v < best_v:
                best, best_v = cell, v
        return best

    # -- elements -------------------------------------------------------------------------------------------
    def entrances(self) -> list[int]:
        kp_names = {k.id: k.name for k in self.lay.key_points}
        out: list[int] = []
        for eid, (x, y) in self.ctx.entrance_points:
            cell = self.grid.nearest_passable(x, y, self.r, 1.5)
            label = kp_names.get(eid, f"Entrance ({eid})")
            if cell is None:
                self.warnings.append(f"{label} is not on walkable floor and was ignored.")
                continue
            if self.f_main is None:
                self.main_cell = cell
                self.f_main = self.router.field(cell)
            elif not self.reachable(cell):
                self.warnings.append(f"{label} cannot be reached from the main entrance and was ignored.")
                continue
            out.append(self.add_node(f"entrance:{eid}", "entrance", cell, label))
        if not out:
            self.errors.append("No usable entrance: mark a door as an entrance or add an Entrance key point "
                               "on walkable floor.")
        return out

    def departures(self, entrances: list[int]) -> list[int]:
        out = list(entrances)
        for k in self.lay.key_points:
            if k.kind == "exit":
                cell = self.snap(*k.position)
                if cell is not None:
                    out.append(self.add_node(f"departure:{k.id}", "departure", cell, k.name))
        return out

    def exits(self) -> list[ExitInfo]:
        wmap = self.lay.wall_map()
        out: list[ExitInfo] = []
        for op, _center in self.ctx.exit_list:
            # the approach point on the inside of the door: the side that is walkable without snapping far
            cell, best = None, math.inf
            for x, y in opening_approach_points(op, wmap[op.wall_id], 0.45):
                c = self.snap(x, y, 0.8)
                if c is not None and math.dist(self.grid.to_xy(*c), (x, y)) < best:
                    cell, best = c, math.dist(self.grid.to_xy(*c), (x, y))
            if cell is None:
                self.warnings.append(f"Exit {op.id} cannot be reached from the main entrance.")
                continue
            label = f"{'Entrance/exit' if op.is_entrance else 'Exit'} {op.id}"
            out.append(ExitInfo(self.add_node(f"exit:{op.id}", "exit", cell, label), float(op.width), label,
                                bool(op.is_entrance)))
        return out

    def stations(self, approach_field: np.ndarray) -> list[Station]:
        objs = [o for o in self.lay.objects if object_role(o) is not None]
        roles = {o.id: object_role(o) for o in objs}
        # key points marking the customer side of a nearby service object
        assoc: dict[str, tuple[float, float]] = {}
        kp_only: list[tuple[str, str, str, tuple[float, float]]] = []  # (role, id, label, position)
        for k in self.lay.key_points:
            compat = KP_COMPATIBLE.get(k.kind)
            if compat is None and k.kind not in KP_ROLE:
                continue
            best, best_d = None, KP_ASSOC_DIST
            for o in objs:
                if compat and roles[o.id] in compat:
                    d = self.ctx.footprint(o).distance(Point(k.position))
                    if d <= best_d and o.id not in assoc:
                        best, best_d = o, d
            if best is not None:
                assoc[best.id] = k.position
            elif k.kind in KP_ROLE:
                kp_only.append((KP_ROLE[k.kind], k.id, k.name, k.position))

        out: list[Station] = []
        unreachable: list[str] = []
        for req in self.opt.stations:
            members: list[tuple[str, str, tuple[int, int], float]] = []  # (object id, label, cell, field value)
            matched = req.roles[0]
            for role in req.roles:
                matched = role
                for o in objs:
                    if roles[o.id] != role:
                        continue
                    label = o.label or req.label
                    if o.id in assoc:
                        cell = self.snap(*assoc[o.id])
                    else:
                        cell = self.approach(self.ctx.footprint(o), approach_field)
                    if cell is None:
                        if o.id not in unreachable:
                            unreachable.append(o.id)
                            self.warnings.append(f"{label} cannot be reached from the entrance and was left out.")
                        continue
                    members.append((o.id, label, cell, float(approach_field[self.router.flat(cell)])))
                if not members:  # a key point alone can stand in for a missing object
                    for r_, kid, name, pos in kp_only:
                        if r_ == role:
                            cell = self.snap(*pos)
                            if cell is not None:
                                members.append((kid, name, cell, float(approach_field[self.router.flat(cell)])))
                                self.warnings.append(f"No {req.label.lower()} object found: the '{name}' key "
                                                     f"point is used as a single {req.label.lower()}.")
                if members:
                    break
            if not members:
                if req.required_message:
                    self.errors.append(req.required_message)
                continue
            if req.bank:
                oid, label, cell, _ = min(members, key=lambda m: m[3])
                labels = list(dict.fromkeys(m[1] for m in members))
                st = Station(id=f"{req.name}:{oid}", name=req.name, role=matched, label=" / ".join(labels[:3]),
                             node=self.add_node(f"station:{req.name}:{oid}", "station", cell, labels[0]),
                             servers=len(members), object_ids=[m[0] for m in members])
                out.append(st)
            else:
                for oid, label, cell, _ in members:
                    out.append(Station(id=f"{req.name}:{oid}", name=req.name, role=matched, label=label,
                                       node=self.add_node(f"station:{req.name}:{oid}", "station", cell, label),
                                       servers=1, object_ids=[oid]))
        return out

    def kitchen(self) -> int | None:
        for k in self.lay.key_points:
            if k.kind == "kitchen":
                cell = self.snap(*k.position, max_dist=2.0)
                if cell is not None:
                    return self.add_node(f"kitchen:{k.id}", "kitchen", cell, k.name)
        for o in self.lay.objects:
            if object_role(o) == "kitchen":
                cell = self.approach(self.ctx.footprint(o), self.f_main)  # type: ignore[arg-type]
                if cell is not None:
                    return self.add_node(f"kitchen:{o.id}", "kitchen", cell, o.label or "Kitchen")
        for z in self.lay.zones:
            if z.kind == "kitchen":
                p = polygon_from_coords(z.polygon).representative_point()
                cell = self.snap(p.x, p.y, max_dist=2.0)
                if cell is not None:
                    return self.add_node(f"kitchen:{z.id}", "kitchen", cell, z.name)
        return None

    def depot(self, stations: list[Station]) -> int | None:
        for st in stations:
            if st.name == "packing":
                return st.node
        for kind in ("packing", "dock"):
            for k in self.lay.key_points:
                if k.kind == kind:
                    cell = self.snap(*k.position, max_dist=2.0)
                    if cell is not None:
                        return self.add_node(f"depot:{k.id}", "depot", cell, k.name)
        for z in self.lay.zones:
            if z.kind == "packing":
                p = polygon_from_coords(z.polygon).representative_point()
                cell = self.snap(p.x, p.y, max_dist=2.0)
                if cell is not None:
                    return self.add_node(f"depot:{z.id}", "depot", cell, z.name)
        return None

    def seat_groups(self) -> list[SeatGroup]:
        objs = self.lay.objects
        fp = self.ctx.footprint

        def loose(o: LayoutObject) -> bool:
            return o.seats == 1 and o.category in ("chair", "stool")

        bare = [o for o in objs if o.seats == 0 and o.category in ("table", "desk")]
        raw: list[tuple[str, str, str, list[LayoutObject], int, list[tuple[float, float]]]] = []
        counters: dict[str, int] = {}

        def default_label(kind: str) -> str:
            counters[kind] = counters.get(kind, 0) + 1
            return f"{kind.replace('_', ' ').capitalize()} {counters[kind]}"

        for o in objs:
            if o.seats > 0 and not loose(o):
                raw.append((o.id, o.label or default_label("table" if o.category == "table" else o.category),
                            o.category, [o], o.seats, seat_positions(o)))
        attached: dict[str, list[LayoutObject]] = {}
        free_seats: list[LayoutObject] = []
        for ch in (o for o in objs if loose(o)):
            best, best_d = None, 0.8
            for t in bare:
                d = fp(ch).distance(fp(t))
                if d <= best_d:
                    best, best_d = t, d
            if best is None:
                free_seats.append(ch)
            else:
                attached.setdefault(best.id, []).append(ch)
        for t in bare:
            chairs = attached.get(t.id)
            if chairs:
                raw.append((t.id, t.label or default_label("table"), t.category, [t, *chairs], len(chairs),
                            [c.position for c in chairs]))
        # loose seats not at a table: chain neighbours (bar stools, benches of chairs) into shared rows
        clusters: list[list[LayoutObject]] = []
        for ch in free_seats:
            home = None
            for cl in clusters:
                if any(fp(ch).distance(fp(o)) <= 0.9 for o in cl):
                    home = cl
                    break
            if home is None:
                clusters.append([ch])
            else:
                home.append(ch)
        for cl in clusters:
            raw.append((cl[0].id, cl[0].label or default_label("bar seats" if len(cl) > 1 else "seat"), "bar", cl,
                        len(cl), [c.position for c in cl]))

        out: list[SeatGroup] = []
        for gid, label, kind, members, cap, seats in raw:
            union = unary_union([fp(m) for m in members])
            cell = self.approach(union, self.f_main)  # type: ignore[arg-type]
            if cell is None:
                self.warnings.append(f"{label} cannot be reached from the entrance and was left out.")
                continue
            node = self.add_node(f"seat:{gid}", "table", cell, label)
            out.append(SeatGroup(id=gid, label=label, kind=kind, capacity=int(cap), node=node,
                                 seats=[(round(x, 3), round(y, 3)) for x, y in seats]))
        return out

    def locations(self, mode: str) -> list[Location]:
        """Shelf faces (browse) or rack/shelving sides (pick) people walk to.

        A rectangular object is used from its long sides: both for double-sided items, otherwise the side
        reachable from the entrance. Pick faces come from ``attributes.pick_faces`` (split over the sides),
        else one per metre of face. Standing spots are spread along the face, 0.45 m out, 0.9 m apart.
        """
        cats = BROWSE_CATEGORIES if mode == "browse" else PICK_CATEGORIES
        found: list[tuple[str, str, tuple[int, int], int, str, str, list[tuple[float, float]]]] = []
        for o in self.lay.objects:
            if o.category not in cats:
                continue
            item = get_item(o.library_id)
            attrs = {**(item.attributes if item else {}), **(o.attributes or {})}
            w, d = o.size[0], o.size[1]
            name = o.label or (item.name if item else o.category)
            cos_r, sin_r = math.cos(o.rotation), math.sin(o.rotation)

            def world(lx: float, ly: float) -> tuple[float, float]:
                return (o.position[0] + lx * cos_r - ly * sin_r, o.position[1] + lx * sin_r + ly * cos_r)

            sides: list[tuple[str, tuple[int, int], list[tuple[float, float]]]] = []
            if o.shape == "round":
                cell = self.approach(self.ctx.footprint(o), self.f_main)  # type: ignore[arg-type]
                if cell is not None:
                    r = max(w, d) / 2 + 0.45
                    n = max(1, int(2 * math.pi * r / SPOT_SPACING))
                    spots = [world(r * math.cos(2 * math.pi * k / n), r * math.sin(2 * math.pi * k / n))
                             for k in range(n)]
                    sides.append(("all", cell, self._spots_at(spots)))
            else:
                long_x = w >= d
                depth, length = (d, w) if long_x else (w, d)
                normals = [(0.0, -1.0), (0.0, 1.0)] if long_x else [(-1.0, 0.0), (1.0, 0.0)]
                cand = []
                for k, (nx, ny) in enumerate(normals):
                    off = depth / 2 + 0.45
                    cell = self.snap(*world(nx * off, ny * off), max_dist=0.6)
                    if cell is None:
                        continue
                    along = axis_steps(-length / 2, length / 2, SPOT_SPACING, 0.45)
                    pts = [world(nx * off + (t if long_x else 0.0), ny * off + (0.0 if long_x else t))
                           for t in along]
                    cand.append((("front", "back")[k], cell, self._spots_at(pts)))
                if not attrs.get("double_sided") and len(cand) > 1:
                    cand = [min(cand, key=lambda c: self.f_main[self.router.flat(c[1])])]  # type: ignore[index]
                sides = cand
            if not sides:
                self.warnings.append(f"{name} cannot be reached and was left out.")
                continue
            total_faces = attrs.get("pick_faces")
            for side, cell, spots in sides:
                faces = (max(1, round(float(total_faces) / len(sides))) if total_faces
                         else max(1, round(max(w, d) / 1.0)))
                label = name if len(sides) == 1 else f"{name} ({side})"
                found.append((f"{o.id}:{side}", label, cell, int(faces), o.id, o.category,
                              spots or [self.xy(cell)]))
        if len(found) > MAX_LOCATIONS:
            found = self._merge_locations(found)
        out = []
        for lid, label, cell, faces, oid, cat, spots in found:
            node = self.add_node(f"loc:{lid}", "location", cell, label)
            out.append(Location(id=lid, label=label, node=node, faces=faces, object_id=oid, category=cat,
                                spots=spots))
        return out

    def _spots_at(self, points: list[tuple[float, float]]) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for x, y in points:
            cell = self.grid.nearest_passable(x, y, self.r, 0.3)
            if self.reachable(cell):
                p = self.xy(cell)  # type: ignore[arg-type]
                if p not in out:
                    out.append(p)
        return out

    def _merge_locations(self, found: list) -> list:
        n0 = len(found)
        size = 2.0
        while True:
            bins: dict[tuple[int, int], list] = {}
            for f in found:
                x, y = self.xy(f[2])
                bins.setdefault((int(x // size), int(y // size)), []).append(f)
            if len(bins) <= MAX_LOCATIONS:
                break
            size *= 1.5
        merged = []
        for members in bins.values():
            cx = sum(self.xy(m[2])[0] for m in members) / len(members)
            cy = sum(self.xy(m[2])[1] for m in members) / len(members)
            rep = min(members, key=lambda m: math.dist(self.xy(m[2]), (cx, cy)))
            label = rep[1] if len(members) == 1 else f"{rep[1]} (+{len(members) - 1} nearby)"
            spots = [sp for m in members for sp in m[6]][:16]
            merged.append((rep[0], label, rep[2], sum(m[3] for m in members), rep[4], rep[5], spots))
        self.warnings.append(f"{n0} pick/shelf locations were merged into {len(merged)} areas of about "
                             f"{size:.0f} m to keep the walking network small.")
        return merged

    def standing(self) -> tuple[int | None, list[tuple[float, float]]]:
        polys = [polygon_from_coords(z.polygon) for z in self.lay.zones if z.kind in STANDING_ZONES]
        pts: list[tuple[int, int]] = []
        for poly in polys:
            for x, y in _lattice(poly, 0.8, 0.3):
                cell = self.grid.nearest_passable(x, y, self.r, 0.3)
                if self.reachable(cell):
                    pts.append(cell)  # type: ignore[arg-type]
        anchor = None
        if not pts:
            for k in self.lay.key_points:
                if k.kind in ("stage", "buffet", "bar"):
                    anchor = k.position
                    break
            if anchor is None and self.main_cell is not None:
                anchor = self.grid.to_xy(*self.main_cell)
            if anchor is not None:
                for dx in _offsets(4.0, 0.8):
                    for dy in _offsets(4.0, 0.8):
                        cell = self.grid.nearest_passable(anchor[0] + dx, anchor[1] + dy, self.r, 0.3)
                        if self.reachable(cell) and math.hypot(dx, dy) <= 4.0:
                            pts.append(cell)  # type: ignore[arg-type]
        pts = list(dict.fromkeys(pts))
        if not pts:
            return None, []
        if len(pts) > MAX_STANDING_SPOTS:
            step = len(pts) / MAX_STANDING_SPOTS
            pts = [pts[int(i * step)] for i in range(MAX_STANDING_SPOTS)]
        cx = sum(self.xy(p)[0] for p in pts) / len(pts)
        cy = sum(self.xy(p)[1] for p in pts) / len(pts)
        home = min(pts, key=lambda p: math.dist(self.xy(p), (cx, cy)))
        node = self.add_node("standing:main", "standing", home, "Standing area")
        return node, [self.xy(p) for p in pts]

    # -- queues ----------------------------------------------------------------------------------------------
    def queue_slots(self, stations: list[Station], feed: int) -> None:
        """Queue slots per station, 0.6 m apart, head first.

        1. the marked queue zone(s) within 3 m of the service point, shared between neighbouring service points
           by proximity, nearest to the service point first;
        2. then the line continues along the walking path toward ``feed`` (the entrance, or the shop floor);
        3. then people gather around the end of the line (spill-over).
        Steps 2 and 3 extend all lines one slot at a time, so neighbouring lines share the floor fairly.
        """
        queued = [s for s in stations if any(r.name == s.name and r.queue for r in self.opt.stations)]
        if not queued:
            return
        zone_pts: dict[str, list[tuple[float, float, float, float]]] = {s.id: [] for s in queued}
        for z in self.lay.zones:
            if z.kind != "queue":
                continue
            poly = polygon_from_coords(z.polygon)
            near = [s for s in queued if poly.distance(Point(self.xy(self.cells[s.node]))) <= ZONE_ASSOC_DIST]
            if not near:
                continue
            for x, y, u, v in _lattice_uv(poly, SLOT_SPACING, SLOT_SPACING / 2, cross=LANE_SPACING):
                owner = min(near, key=lambda s: math.dist((x, y), self.xy(self.cells[s.node])))
                zone_pts[owner.id].append((x, y, u, v))
        cap = self.opt.max_queue_slots
        taken: list[tuple[float, float]] = [self.xy(self.cells[s.node]) for s in queued]
        lines: dict[str, list[tuple[int, int]]] = {}

        def free(p: tuple[float, float]) -> bool:
            return all(math.dist(p, q) >= 0.45 for q in taken)

        for st in queued:
            fld = self.router.field(self.cells[st.node])
            usable: list[tuple[float, float, tuple[int, int]]] = []
            dists: list[float] = []
            for x, y, u, v in zone_pts[st.id]:
                cell = self.grid.to_cell(x, y)
                if not self.grid.in_bounds(*cell) or not self.router.passable[cell]:
                    continue
                d = fld[self.router.flat(cell)]
                if math.isfinite(d) and d > 0.3:
                    usable.append((u, v, cell))
                    dists.append(float(d))
            line: list[tuple[int, int]] = []
            if usable:
                head = min(range(len(usable)), key=lambda i: dists[i])
                for cell in _serpentine(usable, head):
                    p = self.xy(cell)
                    if len(line) < cap and free(p):
                        line.append(cell)
                        taken.append(p)
            lines[st.id] = line

        feed_cell = self.cells[feed]
        feed_xy = self.xy(feed_cell)
        doors = [self.xy(self.cells[i]) for i, k in enumerate(self.kinds) if k in ("entrance", "exit")]

        def candidates(st: Station):
            line = lines[st.id]
            start = line[-1] if line else self.cells[st.node]
            chain = self.router.cell_chain(feed_cell, start)
            for flat_cell in (chain[::-1] if chain else []):
                cell = divmod(flat_cell, self.router.nx)
                p = self.xy(cell)
                if math.dist(p, feed_xy) < 1.0:
                    break
                end = line[-1] if line else self.cells[st.node]
                if math.dist(p, self.xy(end)) >= SLOT_SPACING:
                    yield cell
            end = line[-1] if line else self.cells[st.node]
            ex, ey = self.xy(end)
            fld_end = self.router.field(end)
            spill: list[tuple[float, tuple[int, int]]] = []
            steps = _offsets(3.0, SPILL_SPACING)
            for dx in steps:
                for dy in steps:
                    cell = self.grid.to_cell(ex + float(dx), ey + float(dy))
                    if not self.grid.in_bounds(*cell) or not self.router.passable[cell]:
                        continue
                    v = fld_end[self.router.flat(cell)]
                    if math.isfinite(v) and v <= 4.0 and \
                            all(math.dist(self.xy(cell), d) >= 1.2 for d in doors):
                        spill.append((float(v), cell))
            spill.sort()
            for _, cell in spill:
                yield cell

        gens = {st.id: candidates(st) for st in queued}
        active = [st for st in queued if len(lines[st.id]) < cap]
        while active:
            for st in list(active):
                placed = False
                for cell in gens[st.id]:
                    p = self.xy(cell)
                    if free(p):
                        lines[st.id].append(cell)
                        taken.append(p)
                        placed = True
                        break
                if not placed or len(lines[st.id]) >= cap:
                    active.remove(st)
        for st in queued:
            st.slots = [self.add_node(f"slot:{st.id}:{i}", "slot", c, f"{st.label} queue {i + 1}", source=False)
                        for i, c in enumerate(lines[st.id])]

    def station_spots(self, stations: list[Station]) -> None:
        """Where people stand around each service point.

        * ``service_spots``: where customers being served stand (along the counter, within 1.2 m), so a group or
          several desks of a bank do not stack on one point;
        * ``spots`` (stations with a waiting area, e.g. the café pickup counter): a waiting crowd within 2 m.
        Both stay on the customer side (walking distance from the service point) and clear of queue slots.
        """
        names = [r.name for r in self.opt.stations if r.waiting_area]
        slot_xy = [self.xy(self.cells[n]) for st in stations for n in st.slots]
        for st in stations:
            st.service_spots = self._area_spots(st, 1.2, 0.7, max(3, 2 * st.servers), slot_xy)
            if st.name in names:
                st.spots = self._area_spots(st, SPOT_RADIUS_M, SPOT_SPACING, MAX_SPOTS,
                                            slot_xy + st.service_spots[:1])

    def _area_spots(self, st: Station, radius: float, spacing: float, max_n: int,
                    avoid: list[tuple[float, float]]) -> list[tuple[float, float]]:
        st_cell = self.cells[st.node]
        sx, sy = self.xy(st_cell)
        fld = self.router.field(st_cell)
        cand: list[tuple[float, tuple[float, float]]] = []
        steps = _offsets(radius, spacing)
        for dx in steps:
            for dy in steps:
                if math.hypot(dx, dy) > radius + 1e-9:
                    continue
                cell = self.grid.to_cell(sx + float(dx), sy + float(dy))
                if not self.grid.in_bounds(*cell) or not self.router.passable[cell]:
                    continue
                v = fld[self.router.flat(cell)]
                if not math.isfinite(v) or v > radius * 1.6:
                    continue
                p = self.xy(cell)
                if any(math.dist(p, q) < 0.45 for q in avoid) or any(p == q for _, q in cand):
                    continue
                cand.append((float(v), p))
        cand.sort()
        return [p for _, p in cand[:max_n]] or [(sx, sy)]

    # -- distances ----------------------------------------------------------------------------------------------
    def distances(self) -> tuple[np.ndarray, dict[tuple[int, int], tuple[tuple[float, float], ...]]]:
        """Walking distances between all nodes and polylines for the pairs agents actually walk.

        Every node except queue slots is a *source*: one Dijkstra tree per source gives its distance to all nodes
        (slots included) and the paths to them. Slot-to-slot distances are straight lines (never walked).
        Polylines are skipped for table↔table pairs and kept only between each shelf/pick location and its
        ``KNN_LOCATION_PATHS`` nearest locations (other pairs fall back to a straight line for density sampling;
        their walking distance is still exact).
        """
        n = len(self.ids)
        flat = np.array([self.router.flat(c) for c in self.cells], dtype=np.int64)
        pos = np.array([self.xy(c) for c in self.cells], dtype=np.float64).reshape(n, 2)
        dist = np.sqrt(((pos[:, None, :] - pos[None, :, :]) ** 2).sum(axis=2))
        sources = [i for i in range(n) if self.is_source[i]]
        is_loc = [k == "location" for k in self.kinds]
        loc_idx = [i for i in range(n) if is_loc[i]]
        knn: dict[int, set[int]] = {}
        if len(loc_idx) > KNN_LOCATION_PATHS + 1:
            sub = dist[np.ix_(loc_idx, loc_idx)]
            for row, i in enumerate(loc_idx):
                nearest = np.argsort(sub[row], kind="stable")[: KNN_LOCATION_PATHS + 1]
                knn[i] = {loc_idx[j] for j in nearest.tolist()}
        paths: dict[tuple[int, int], tuple[tuple[float, float], ...]] = {}
        for s in sources:
            fld = self.router.field(self.cells[s])
            dist[s, :] = fld[flat]
            targets = []
            for t in range(n):
                if t == s or (self.is_source[t] and t < s) or not math.isfinite(dist[s, t]):
                    continue
                if self.kinds[s] == "table" and self.kinds[t] == "table":
                    continue
                if knn and is_loc[s] and is_loc[t] and t not in knn[s] and s not in knn[t]:
                    continue
                targets.append(t)
            if targets:
                lines = self.router.polylines(self.cells[s], [self.cells[t] for t in targets])
                for t, line in zip(targets, lines):
                    if line is not None:
                        paths[(s, t) if s < t else (t, s)] = line if s < t else tuple(reversed(line))
        for s in sources:
            for t in range(n):
                if not self.is_source[t]:
                    dist[t, s] = dist[s, t]
        src_block = np.ix_(sources, sources)
        dist[src_block] = np.minimum(dist[src_block], dist[src_block].T)
        np.fill_diagonal(dist, 0.0)
        return dist, paths

    # -- density grid ---------------------------------------------------------------------------------------------
    def density_grid(self, door_points: list[tuple[float, float]]) -> DensityGrid:
        """0.5 m grid with the walkable m² of each cell and the cells within 1.5 m of a door."""
        g = self.grid
        ny, nx = g.shape
        ox, oy = g.origin
        res = g.resolution
        cols = max(1, int(math.ceil(nx * res / CELL_M)))
        rows = max(1, int(math.ceil(ny * res / CELL_M)))
        rr, cc = np.nonzero(g.free)
        xs = ox + (cc + 0.5) * res
        ys = oy + (rr + 0.5) * res
        ci = np.clip(((xs - ox) // CELL_M).astype(np.int64), 0, cols - 1)
        ri = np.clip(((ys - oy) // CELL_M).astype(np.int64), 0, rows - 1)
        area = np.bincount(ri * cols + ci, minlength=rows * cols).astype(np.float64) * res * res
        gx = ox + (np.arange(cols) + 0.5) * CELL_M
        gy = oy + (np.arange(rows) + 0.5) * CELL_M
        mx, my = np.meshgrid(gx, gy)
        door = np.zeros(rows * cols, dtype=bool)
        for x, y in door_points:
            door |= np.hypot(mx.ravel() - x, my.ravel() - y) <= 1.5
        return DensityGrid(origin=(round(ox, 4), round(oy, 4)), cell=CELL_M, cols=cols, rows=rows,
                           area=area, door_mask=door)


def build_geometry(layout: Layout, options: GeometryOptions, level_id: str | None = None) -> SimGeometry:
    """Build the simulation geometry for one level (see the module docstring)."""
    b = _Builder(layout, options, level_id)
    entrances = b.entrances()
    if not entrances:
        raise ScenarioValidationError(b.errors)
    departures = b.departures(entrances)
    exits = b.exits()
    interior = None
    if options.approach_from == "interior":
        cats = BROWSE_CATEGORIES if options.locations == "browse" else PICK_CATEGORIES
        geoms = [b.ctx.footprint(o) for o in b.lay.objects if o.category in cats]
        if geoms:
            interior = b.ctx.field_from_geometries("sim:interior", geoms, b.r).ravel()
    approach_field = interior if interior is not None else b.f_main
    stations = b.stations(approach_field)  # type: ignore[arg-type]
    kitchen = b.kitchen() if options.kitchen else None
    depot = b.depot(stations) if options.depot else None
    seat_groups = b.seat_groups() if options.seats else []
    locations = b.locations(options.locations) if options.locations != "none" else []
    standing_node, standing_spots = b.standing() if options.standing else (None, [])
    feed = entrances[0]
    if options.queue_feed == "interior" and locations:
        cx = sum(b.xy(b.cells[l.node])[0] for l in locations) / len(locations)
        cy = sum(b.xy(b.cells[l.node])[1] for l in locations) / len(locations)
        feed = min((l.node for l in locations), key=lambda n: math.dist(b.xy(b.cells[n]), (cx, cy)))
    b.queue_slots(stations, feed)
    b.station_spots(stations)
    dist, paths = b.distances()

    door_pts = [b.xy(b.cells[i]) for i in entrances] + [b.xy(b.cells[e.node]) for e in exits]
    density = b.density_grid(door_pts)
    pos = [b.xy(c) for c in b.cells]
    node_cell = [density.cell_of(x, y) for x, y in pos]
    landmark_kinds = ("entrance", "exit", "station", "table", "location", "kitchen", "depot", "standing")
    landmarks = [(x, y, lbl) for (x, y), lbl, k in zip(pos, b.labels, b.kinds) if k in landmark_kinds]
    stats = {
        "nodes": len(b.ids),
        "walk_sources": sum(b.is_source),
        "polylines": len(paths),
        "entrances": len(entrances),
        "exits": len(exits),
        "stations": {st.id: {"label": st.label, "servers": st.servers, "queue_slots": len(st.slots)}
                     for st in stations},
        "seat_groups": len(seat_groups),
        "seats": sum(g.capacity for g in seat_groups),
        "locations": len(locations),
        "nav_resolution_m": b.grid.resolution,
        "density_grid": {"cols": density.cols, "rows": density.rows, "cell_m": density.cell},
        "build_s": round(time.perf_counter() - b.t0, 3),
    }
    return SimGeometry(
        level_id=b.level, node_ids=b.ids, node_kinds=b.kinds, node_labels=b.labels, node_pos=pos,
        node_cell=node_cell, dist=dist, paths=paths, entrances=entrances, departures=departures, exits=exits,
        stations=stations, seat_groups=seat_groups, locations=locations, kitchen=kitchen, depot=depot,
        standing_node=standing_node, standing_spots=standing_spots, density=density, landmarks=landmarks,
        warnings=b.warnings, errors=b.errors, stats=stats,
    )
