"""Grid navigation over the walkable floor: geodesic distance fields and shortest paths.

The walkable polygon is rasterised; a distance transform gives each cell its clearance to the nearest
obstacle, so one grid answers queries for agents of different widths (people, wheelchairs, forklifts).
Shortest paths use Dijkstra on a 16-connected lattice (≈2.7 % worst-case length error, no corner cutting),
followed by line-of-sight smoothing for drawn routes.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import shapely
from scipy import ndimage
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry

MAX_CELLS = 400_000
_NEIGHBOURS = [  # (dy, dx, cost-in-cells, cells that must be free to avoid corner cutting)
    (0, 1, 1.0, []),
    (1, 0, 1.0, []),
    (1, 1, math.sqrt(2), [(0, 1), (1, 0)]),
    (1, -1, math.sqrt(2), [(0, -1), (1, 0)]),
    (1, 2, math.sqrt(5), [(0, 1), (1, 1)]),
    (2, 1, math.sqrt(5), [(1, 0), (1, 1)]),
    (2, -1, math.sqrt(5), [(1, 0), (1, -1)]),
    (1, -2, math.sqrt(5), [(0, -1), (1, -1)]),
]


def choose_resolution(area_bounds: tuple[float, float, float, float], preferred: float = 0.1) -> float:
    minx, miny, maxx, maxy = area_bounds
    w, h = max(maxx - minx, 0.1), max(maxy - miny, 0.1)
    res = preferred
    while (w / res) * (h / res) > MAX_CELLS:
        res *= 1.25
    return res


@dataclass
class NavGrid:
    origin: tuple[float, float]
    resolution: float
    free: np.ndarray            # bool [ny, nx] – cell centre inside the walkable area
    clearance: np.ndarray       # float [ny, nx] – metres to the nearest blocked cell centre (±res/2 of true)
    bonus: np.ndarray | None = None  # extra clearance granted in door gaps (doors may be narrower than routes)
    _graphs: dict[float, tuple[csr_matrix, np.ndarray, np.ndarray]] = field(default_factory=dict, repr=False)

    @classmethod
    def from_geometry(cls, walkable: BaseGeometry, resolution: float = 0.1, pad: float = 0.5,
                      bonus_regions: list[tuple[BaseGeometry, float]] | None = None) -> "NavGrid":
        if walkable.is_empty:
            return cls((0.0, 0.0), resolution, np.zeros((1, 1), bool), np.zeros((1, 1)))
        minx, miny, maxx, maxy = walkable.bounds
        resolution = choose_resolution((minx, miny, maxx, maxy), resolution)
        minx, miny = minx - pad, miny - pad
        nx = int(math.ceil((maxx + pad - minx) / resolution))
        ny = int(math.ceil((maxy + pad - miny) / resolution))
        xs = minx + (np.arange(nx) + 0.5) * resolution
        ys = miny + (np.arange(ny) + 0.5) * resolution
        gx, gy = np.meshgrid(xs, ys)
        shapely.prepare(walkable)
        free = shapely.contains_xy(walkable, gx.ravel(), gy.ravel()).reshape(ny, nx)
        # Centre-to-centre distance to the closest blocked cell. A corridor of width W then admits radius r
        # exactly when W >= 2r to within half a cell, which keeps 0.9 m wheelchair corridors passable.
        edt = ndimage.distance_transform_edt(free)
        clearance = np.where(free, edt * resolution, 0.0)
        bonus = None
        if bonus_regions:
            bonus = np.zeros_like(clearance)
            for geom, extra in bonus_regions:
                if geom.is_empty:
                    continue
                shapely.prepare(geom)
                inside = shapely.contains_xy(geom, gx.ravel(), gy.ravel()).reshape(ny, nx)
                bonus[inside] = np.maximum(bonus[inside], extra)
        return cls((minx, miny), resolution, free, clearance, bonus)

    # -- coordinates ---------------------------------------------------------------------------------------
    @property
    def shape(self) -> tuple[int, int]:
        return self.free.shape  # type: ignore[return-value]

    def to_cell(self, x: float, y: float) -> tuple[int, int]:
        return (int(math.floor((y - self.origin[1]) / self.resolution)),
                int(math.floor((x - self.origin[0]) / self.resolution)))

    def to_xy(self, r: int, c: int) -> tuple[float, float]:
        return (self.origin[0] + (c + 0.5) * self.resolution, self.origin[1] + (r + 0.5) * self.resolution)

    def in_bounds(self, r: int, c: int) -> bool:
        ny, nx = self.shape
        return 0 <= r < ny and 0 <= c < nx

    def passable(self, radius: float) -> np.ndarray:
        clear = self.clearance if self.bonus is None else self.clearance + self.bonus
        return self.free & (clear >= radius - 1e-9)

    # -- graph -----------------------------------------------------------------------------------------------
    def _graph(self, radius: float) -> tuple[csr_matrix, np.ndarray, np.ndarray]:
        key = round(radius, 3)
        if key in self._graphs:
            return self._graphs[key]
        mask = self.passable(radius)
        ny, nx = mask.shape
        index = -np.ones(mask.shape, dtype=np.int64)
        nodes = np.flatnonzero(mask.ravel())
        index.ravel()[nodes] = np.arange(nodes.size)
        rows, cols, data = [], [], []
        for dy, dx, cost, guards in _NEIGHBOURS:
            ok = np.zeros_like(mask)
            r0, r1 = 0, ny - dy
            c0, c1 = max(0, -dx), nx - max(0, dx)
            if r1 <= r0 or c1 <= c0:
                continue
            src = mask[r0:r1, c0:c1]
            dst = mask[r0 + dy:r1 + dy, c0 + dx:c1 + dx]
            valid = src & dst
            for gy, gx in guards:
                valid &= mask[r0 + gy:r1 + gy, c0 + gx:c1 + gx]
            ok[r0:r1, c0:c1] = valid
            rr, cc = np.nonzero(ok)
            a = index[rr, cc]
            b = index[rr + dy, cc + dx]
            rows.append(a)
            cols.append(b)
            data.append(np.full(a.size, cost * self.resolution))
        n = nodes.size
        if rows:
            g = csr_matrix((np.concatenate(data), (np.concatenate(rows), np.concatenate(cols))), shape=(n, n))
        else:
            g = csr_matrix((n, n))
        self._graphs[key] = (g, index, nodes)
        return self._graphs[key]

    # -- snapping --------------------------------------------------------------------------------------------
    def nearest_passable(self, x: float, y: float, radius: float, max_dist: float = 1.5) -> tuple[int, int] | None:
        mask = self.passable(radius)
        r, c = self.to_cell(x, y)
        if self.in_bounds(r, c) and mask[r, c]:
            return r, c
        k = int(math.ceil(max_dist / self.resolution))
        ny, nx = mask.shape
        r0, r1 = max(0, r - k), min(ny, r + k + 1)
        c0, c1 = max(0, c - k), min(nx, c + k + 1)
        if r0 >= r1 or c0 >= c1:
            return None
        win = mask[r0:r1, c0:c1]
        cand = np.argwhere(win)
        if cand.size == 0:
            return None
        cand += np.array([r0, c0])
        cy = self.origin[1] + (cand[:, 0] + 0.5) * self.resolution
        cx = self.origin[0] + (cand[:, 1] + 0.5) * self.resolution
        d = np.hypot(cx - x, cy - y)
        i = int(np.argmin(d))
        if d[i] > max_dist:
            return None
        return int(cand[i, 0]), int(cand[i, 1])

    def cells_near(self, geom: BaseGeometry, radius: float, within: float) -> list[tuple[int, int]]:
        """Passable cells whose centres lie within ``within`` metres of a footprint (approach cells)."""
        mask = self.passable(radius)
        minx, miny, maxx, maxy = geom.bounds
        r0, c0 = self.to_cell(minx - within, miny - within)
        r1, c1 = self.to_cell(maxx + within, maxy + within)
        ny, nx = mask.shape
        r0, c0 = max(r0, 0), max(c0, 0)
        r1, c1 = min(r1, ny - 1), min(c1, nx - 1)
        if r0 > r1 or c0 > c1:
            return []
        sub = mask[r0:r1 + 1, c0:c1 + 1]
        cand = np.argwhere(sub)
        if cand.size == 0:
            return []
        cand += np.array([r0, c0])
        xs = self.origin[0] + (cand[:, 1] + 0.5) * self.resolution
        ys = self.origin[1] + (cand[:, 0] + 0.5) * self.resolution
        near = shapely.dwithin(shapely.points(xs, ys), geom, within)
        return [(int(r), int(c)) for r, c in cand[near]]

    # -- queries ---------------------------------------------------------------------------------------------
    def distance_field(self, sources: list[tuple[int, int]], radius: float) -> np.ndarray:
        """Geodesic distance (m) from the nearest source to every cell; ``inf`` where unreachable."""
        g, index, nodes = self._graph(radius)
        out = np.full(self.shape, np.inf)
        src = [int(index[r, c]) for r, c in sources if self.in_bounds(r, c) and index[r, c] >= 0]
        if not src or nodes.size == 0:
            return out
        dist = dijkstra(g, directed=False, indices=src, min_only=True)
        out.ravel()[nodes] = dist
        return out

    def path(self, start: tuple[float, float], goal: tuple[float, float], radius: float,
             snap: float = 1.5) -> tuple[float, list[tuple[float, float]]] | None:
        """Shortest walking path (length in m, smoothed polyline) or ``None`` when unreachable."""
        s = self.nearest_passable(*start, radius=radius, max_dist=snap)
        t = self.nearest_passable(*goal, radius=radius, max_dist=snap)
        if s is None or t is None:
            return None
        g, index, nodes = self._graph(radius)
        si, ti = int(index[s]), int(index[t])
        if si == ti:
            return 0.0, [start, goal]
        dist, pred = dijkstra(g, directed=False, indices=si, return_predecessors=True)
        if not np.isfinite(dist[ti]):
            return None
        seq = [ti]
        while seq[-1] != si:
            p = pred[seq[-1]]
            if p < 0:
                return None
            seq.append(int(p))
        seq.reverse()
        ny, nx = self.shape
        cells = [divmod(int(nodes[i]), nx) for i in seq]
        pts = self._smooth(cells, radius)
        poly = [start] + pts[1:-1] + [goal] if len(pts) >= 2 else [start, goal]
        # the smoothed polyline is close to the true geodesic; the lattice length overestimates by up to ~2.7 %
        length = sum(math.dist(poly[k], poly[k + 1]) for k in range(len(poly) - 1))
        return min(length, float(dist[ti]) + math.dist(start, self.to_xy(*s)) + math.dist(goal, self.to_xy(*t))), poly

    def _line_free(self, a: tuple[int, int], b: tuple[int, int], mask: np.ndarray) -> bool:
        (r0, c0), (r1, c1) = a, b
        n = int(max(abs(r1 - r0), abs(c1 - c0)) * 2) + 1
        rr = np.rint(np.linspace(r0, r1, n)).astype(int)
        cc = np.rint(np.linspace(c0, c1, n)).astype(int)
        return bool(mask[rr, cc].all())

    def _smooth(self, cells: list[tuple[int, int]], radius: float) -> list[tuple[float, float]]:
        if len(cells) <= 2:
            return [self.to_xy(*c) for c in cells]
        mask = self.passable(radius)
        out = [cells[0]]
        i = 0
        while i < len(cells) - 1:
            j = len(cells) - 1
            while j > i + 1 and not self._line_free(cells[i], cells[j], mask):
                j -= 1
            out.append(cells[j])
            i = j
        return [self.to_xy(*c) for c in out]

    def area_with_clearance(self, radius: float) -> float:
        return float(self.passable(radius).sum()) * self.resolution ** 2


def point_cell_distance(field_: np.ndarray, grid: NavGrid, x: float, y: float, radius: float,
                        snap: float = 1.5) -> float:
    cell = grid.nearest_passable(x, y, radius=radius, max_dist=snap)
    if cell is None:
        return math.inf
    return float(field_[cell]) + math.dist((x, y), grid.to_xy(*cell))


def geometry_distance(field_: np.ndarray, grid: NavGrid, geom: BaseGeometry, radius: float,
                      within: float = 0.6) -> float:
    """Distance from the field's sources to the closest approach cell around a footprint."""
    if isinstance(geom, Point):
        return point_cell_distance(field_, grid, geom.x, geom.y, radius)
    cells = grid.cells_near(geom, radius, within + radius)
    if not cells:
        return math.inf
    arr = np.array(cells)
    return float(field_[arr[:, 0], arr[:, 1]].min())
