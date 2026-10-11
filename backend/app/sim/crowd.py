"""Crowd density on a 0.5 m grid: how crowding slows walking (Weidmann) and where it gets congested (Fruin).

Every walking person is placed on the grid every 2 s of simulated time along their path; standing people (queues,
waiting areas, being served) are counted for as long as they stand. Seated people are not counted: they are not in
the circulation space.

* **Density** at a cell = people in the 3 × 3 cells around it (a 1.5 m × 1.5 m window) divided by the walkable floor
  area of those cells.
* **Walking speed**: Weidmann (1993), ``v = v_free * (1 - exp(-1.913 * (1/rho - 1/5.4)))``, with rho the density
  the person will meet in each cell of their path: people walking there at that moment plus half of the people
  standing there (walkers can step around a standing queue or group). Below about 0.5 p/m² nobody is slowed; at
  2 p/m² people walk at about half speed; nobody drops below 20 % of their free speed.
* **Hotspots**: 1-minute average densities rated with Fruin's level of service: the queuing table where most people
  in the window are standing (queues, waiting areas, standing guests), the walkway table where most are walking.
  LOS D or worse counts as congested.
"""
from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass

import numpy as np
from scipy import ndimage

CELL_M = 0.5
SAMPLE_DT_S = 2.0
MIN_WINDOW_AREA_M2 = 1.0   # density windows with less walkable floor (next to walls, shelves) count this much
MIN_CELL_AREA_M2 = 0.1     # cells that are less than 40 % floor are not rated (edge effects)

# Weidmann (1993) fundamental diagram, density in persons per m².
WEIDMANN_GAMMA = 1.913
WEIDMANN_RHO_MAX = 5.4
MIN_SPEED_FACTOR = 0.2
STANDING_OBSTRUCTION = 0.5  # a standing person counts this much toward the density that slows walkers

# Fruin (1971) level of service: upper density bound (p/m²) of A, B, C, D, E; anything denser is F.
LOS_LEVELS = ("A", "B", "C", "D", "E", "F")
FRUIN_WALKWAY = (0.31, 0.43, 0.72, 1.08, 2.17)
FRUIN_QUEUE = (0.83, 1.08, 1.54, 3.57, 5.26)


def weidmann_factor(rho: float) -> float:
    """Walking speed relative to free speed at density ``rho`` (p/m²)."""
    if rho <= 0.05:
        return 1.0
    if rho >= WEIDMANN_RHO_MAX:
        return MIN_SPEED_FACTOR
    return max(MIN_SPEED_FACTOR, 1.0 - math.exp(-WEIDMANN_GAMMA * (1.0 / rho - 1.0 / WEIDMANN_RHO_MAX)))


def fruin_los(density: float, standing: bool = False) -> str:
    """Fruin level of service A–F for a density in p/m² (queuing table for standing crowds)."""
    bounds = FRUIN_QUEUE if standing else FRUIN_WALKWAY
    return LOS_LEVELS[bisect_right(bounds, density)]


def congestion_threshold(standing: bool) -> float:
    """Density at which LOS D starts (congested)."""
    return FRUIN_QUEUE[2] if standing else FRUIN_WALKWAY[2]


def notable_threshold(standing: bool) -> float:
    """Density at which LOS C starts (worth reporting as a hotspot)."""
    return FRUIN_QUEUE[1] if standing else FRUIN_WALKWAY[1]


@dataclass
class DensityGrid:
    """Plain-data description of the 0.5 m density grid (built once per scenario by :mod:`app.sim.geometry`)."""

    origin: tuple[float, float]
    cell: float
    cols: int
    rows: int
    area: np.ndarray        # walkable m² per cell, flat row-major (rows * cols)
    door_mask: np.ndarray   # bool per cell: within 1.5 m of an entrance or exit

    @property
    def size(self) -> int:
        return self.rows * self.cols

    def cell_of(self, x: float, y: float) -> int:
        c = int(math.floor((x - self.origin[0]) / self.cell))
        r = int(math.floor((y - self.origin[1]) / self.cell))
        if 0 <= r < self.rows and 0 <= c < self.cols:
            return r * self.cols + c
        return -1

    def center(self, cell: int) -> tuple[float, float]:
        r, c = divmod(cell, self.cols)
        return (self.origin[0] + (c + 0.5) * self.cell, self.origin[1] + (r + 0.5) * self.cell)

    def window_area(self) -> np.ndarray:
        a = self.area.reshape(self.rows, self.cols).astype(np.float64)
        win = ndimage.uniform_filter(a, size=3, mode="constant") * 9.0
        return np.maximum(win, MIN_WINDOW_AREA_M2).ravel()


@dataclass
class CrowdSummary:
    peak: np.ndarray               # flat, peak 1-minute density per cell (p/m²)
    peak_minute: np.ndarray        # flat, minute of that peak
    standing: np.ndarray           # flat bool, most people around the cell were standing in that minute
    congested_minutes: np.ndarray  # flat, minutes at LOS D or worse
    minute_max: list[float]        # per simulated minute: highest density of a walking crowd anywhere
    peak_walkway: float            # highest density of a walking crowd
    peak_standing: float           # highest density of a standing crowd (queues, waiting areas)
    door_peak: float               # highest density within 1.5 m of a door


class CrowdTracker:
    """Live occupancy of the density grid during one run (see the module docstring for the model)."""

    def __init__(self, grid: DensityGrid, horizon_s: float, sample_dt: float = SAMPLE_DT_S):
        self.grid = grid
        self.dt = sample_dt
        self.n = grid.size
        self.n_min = max(1, int(math.ceil(horizon_s / 60.0)))
        self.win_area = grid.window_area().tolist()
        self.acc = np.zeros((self.n_min, self.n), dtype=np.float32)    # walking person-seconds per minute, cell
        self.acc_st = np.zeros((self.n_min, self.n), dtype=np.float32)  # standing person-seconds
        self.stationary = [0] * self.n                                # standing people right now
        self.moving: dict[int, dict[int, int]] = {}                   # sample step -> cell -> walking people
        self._nbrs: dict[int, tuple[int, ...]] = {}
        self._open: dict[int, tuple[int, int, float]] = {}
        self._next_token = 0
        self._walks = 0

    # -- queries ----------------------------------------------------------------------------------------------
    def neighbours(self, cell: int) -> tuple[int, ...]:
        nb = self._nbrs.get(cell)
        if nb is None:
            cols, rows = self.grid.cols, self.grid.rows
            r, c = divmod(cell, cols)
            nb = tuple(rr * cols + cc for rr in (r - 1, r, r + 1) for cc in (c - 1, c, c + 1)
                       if 0 <= rr < rows and 0 <= cc < cols)
            self._nbrs[cell] = nb
        return nb

    def density_at(self, cell: int, t: float, standing_weight: float = 1.0) -> float:
        """People per m² in the 1.5 m window around ``cell`` at time ``t``: people walking there plus
        ``standing_weight`` × people standing there."""
        nb = self.neighbours(cell)
        st = self.stationary
        standing = 0
        for k in nb:
            standing += st[k]
        people = standing * standing_weight
        moving = self.moving.get(int(t // self.dt))
        if moving:
            for k in nb:
                people += moving.get(k, 0)
        return people / self.win_area[cell]

    # -- walking ------------------------------------------------------------------------------------------------
    def walk(self, cells: list[tuple[int, float]], t0: float, v_free: float, persons: int) -> float:
        """Walk through ``cells`` [(cell, metres)] from ``t0``; returns the duration in seconds.

        Speed in each cell follows Weidmann for the density expected there when the walker arrives; the walker's
        own positions every ``dt`` seconds are then added to the grid for everyone else.
        """
        if not cells:
            return 0.0
        segs: list[tuple[int, float]] = []  # (cell, time leaving the cell)
        t = t0
        for cell, length in cells:
            if length <= 0.0:
                continue
            f = weidmann_factor(self.density_at(cell, t, STANDING_OBSTRUCTION)) if cell >= 0 else 1.0
            t += length / (v_free * f)
            segs.append((cell, t))
        if not segs:
            return 0.0
        t_end = t
        dt = self.dt
        acc, moving, last_min = self.acc, self.moving, self.n_min - 1
        s, k, last = t0, 0, len(segs) - 1
        while s < t_end:
            while k < last and segs[k][1] <= s:
                k += 1
            cell = segs[k][0]
            if cell >= 0:
                acc[min(int(s // 60.0), last_min), cell] += min(dt, t_end - s) * persons
                bucket = moving.get(int(s // dt))
                if bucket is None:
                    bucket = moving[int(s // dt)] = {}
                bucket[cell] = bucket.get(cell, 0) + persons
            s += dt
        self._walks += 1
        if self._walks % 512 == 0:
            self._prune(t0)
        return t_end - t0

    def _prune(self, now: float) -> None:
        old = int(now // self.dt) - 2
        for step in [s for s in self.moving if s < old]:
            del self.moving[step]

    # -- standing -----------------------------------------------------------------------------------------------
    def stand(self, cell: int, persons: int, t: float) -> int:
        """Start counting ``persons`` standing in ``cell``; returns a token for :meth:`leave`."""
        self._next_token += 1
        if cell >= 0 and persons:
            self.stationary[cell] += persons
            self._open[self._next_token] = (cell, persons, t)
        return self._next_token

    def leave(self, token: int, t: float) -> None:
        item = self._open.pop(token, None)
        if item is None:
            return
        cell, persons, t0 = item
        self.stationary[cell] -= persons
        self.add_presence(cell, persons, t0, t)

    def shift(self, cell: int, delta: int) -> None:
        """Adjust the instantaneous standing count (used by queue slots that integrate presence themselves)."""
        if cell >= 0:
            self.stationary[cell] += delta

    def add_presence(self, cell: int, persons: float, t0: float, t1: float) -> None:
        """Add ``persons`` standing in ``cell`` over ``[t0, t1]`` to the per-minute totals."""
        if cell < 0 or persons <= 0 or t1 <= t0:
            return
        acc, last = self.acc_st, self.n_min - 1
        m = int(t0 // 60.0)
        a = t0
        while a < t1 and m <= last:
            b = min(t1, (m + 1) * 60.0)
            acc[m, cell] += (b - a) * persons
            a, m = b, m + 1

    def close(self, t_end: float) -> None:
        """Count everyone still standing up to the end of the run."""
        for token in list(self._open):
            self.leave(token, t_end)

    # -- results ------------------------------------------------------------------------------------------------
    def summarize(self, t_end: float, warmup_s: float) -> CrowdSummary:
        g = self.grid
        rows, cols = g.rows, g.cols
        m0 = min(int(warmup_s // 60.0), self.n_min - 1)
        m1 = max(m0 + 1, min(self.n_min, int(math.ceil(t_end / 60.0 - 1e-9))))
        seconds = np.full(m1 - m0, 60.0, dtype=np.float32)
        tail = t_end - (m1 - 1) * 60.0
        if 0 < tail < 60.0:
            seconds[-1] = tail
        shape = (m1 - m0, rows, cols)
        walk = ndimage.uniform_filter((self.acc[m0:m1] / seconds[:, None]).reshape(shape), size=(1, 3, 3),
                                      mode="constant") * 9.0
        stand = ndimage.uniform_filter((self.acc_st[m0:m1] / seconds[:, None]).reshape(shape), size=(1, 3, 3),
                                       mode="constant") * 9.0
        win = np.asarray(self.win_area, dtype=np.float32).reshape(rows, cols)
        dens = (walk + stand) / win[None, :, :]
        floor = (g.area >= MIN_CELL_AREA_M2).reshape(rows, cols)
        dens[:, ~floor] = 0.0
        dens[dens < 1e-6] = 0.0
        standing = stand > walk
        thr = np.where(standing, congestion_threshold(True), congestion_threshold(False)).astype(np.float32)
        idx = dens.argmax(axis=0)
        peak = np.take_along_axis(dens, idx[None], axis=0)[0]
        peak_standing_flag = np.take_along_axis(standing, idx[None], axis=0)[0]
        congested = (dens >= thr).sum(axis=0).astype(np.float32)
        walking_dens = np.where(standing, 0.0, dens)
        standing_dens = np.where(standing, dens, 0.0)
        minute_max = [0.0] * self.n_min
        for i, v in enumerate(walking_dens.reshape(m1 - m0, -1).max(axis=1).tolist()):
            minute_max[m0 + i] = round(float(v), 3)
        door = g.door_mask.reshape(rows, cols) & floor
        door_peak = float(peak[door].max()) if door.any() else 0.0
        return CrowdSummary(peak=peak.ravel(), peak_minute=(idx + m0).ravel(), standing=peak_standing_flag.ravel(),
                            congested_minutes=congested.ravel(), minute_max=minute_max,
                            peak_walkway=float(walking_dens.max()) if walking_dens.size else 0.0,
                            peak_standing=float(standing_dens.max()) if standing_dens.size else 0.0,
                            door_peak=door_peak)


def find_hotspots(peak: np.ndarray, standing: np.ndarray, grid: DensityGrid, *, top_n: int = 10,
                  separation_m: float = 1.5, landmarks: list[tuple[float, float, str]] | None = None) -> list[dict]:
    """Highest-density places at LOS C or worse, at least ``separation_m`` apart (most severe first).

    ``standing`` flags cells whose peak was a standing crowd (rated with the queuing table). Returns plain dicts
    with ``cell``, ``x``, ``y``, ``peak_density``, ``los``, ``kind`` and ``near``; severity is density relative to
    the LOS D threshold of the cell's table, so queues and walkways rank fairly.
    """
    floor = grid.area >= MIN_CELL_AREA_M2
    notable = np.where(standing, notable_threshold(True), notable_threshold(False))
    cand = np.flatnonzero(floor & (peak >= notable))
    if cand.size == 0:
        return []
    severity = peak[cand] / np.where(standing[cand], congestion_threshold(True), congestion_threshold(False))
    order = cand[np.argsort(-severity, kind="stable")]
    chosen: list[dict] = []
    for cell in order.tolist():
        x, y = grid.center(cell)
        if any(math.hypot(x - h["x"], y - h["y"]) < separation_m for h in chosen):
            continue
        is_st = bool(standing[cell])
        dens = float(peak[cell])
        chosen.append({"cell": cell, "x": round(x, 2), "y": round(y, 2), "peak_density": round(dens, 3),
                       "los": fruin_los(dens, is_st), "kind": "standing" if is_st else "walkway",
                       "near": nearest_landmark(x, y, landmarks)})
        if len(chosen) >= top_n:
            break
    return chosen


def nearest_landmark(x: float, y: float, landmarks: list[tuple[float, float, str]] | None,
                     max_dist: float = 3.0) -> str | None:
    best, best_d = None, max_dist
    for lx, ly, label in landmarks or ():
        d = math.hypot(lx - x, ly - y)
        if d <= best_d:
            best, best_d = label, d
    return best
