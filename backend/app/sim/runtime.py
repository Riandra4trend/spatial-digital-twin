"""SimPy runtime shared by the templates: random streams, walking, staff, queues and measurements.

Conventions every template follows (and the assumptions shown to users repeat):

* Time is in seconds from the scenario start. KPIs only count people who arrive after the warm-up and time after
  the warm-up; the per-minute charts cover the whole scenario.
* Randomness comes from three independent streams derived from the seed: demand (who arrives when), agents (each
  arrival's own traits: speed, patience, service and dwell times, drawn up front in arrival order) and choice
  (layout-dependent choices such as which shelves to visit, also drawn on arrival). The same seed therefore gives
  the same customers in every scenario that shares the demand profile, which makes option-vs-baseline comparisons
  much sharper (common random numbers).
* Walking uses the shortest walkable path from :mod:`app.sim.geometry`; speed is the person's own free speed slowed
  by crowding (Weidmann, see :mod:`app.sim.crowd`).
"""
from __future__ import annotations

import math
import time
from collections.abc import Callable, Generator, Iterable
from dataclasses import dataclass
from typing import Any

import numpy as np
import simpy

from .crowd import CrowdTracker
from .demand import Arrival, generate_arrivals
from .geometry import SimGeometry, Station
from .schemas import ScenarioConfig

WALL_LIMIT_S = 110.0     # a single seed never runs longer than this (wall clock)
PATH_SAMPLE_M = 0.25     # walking paths are evaluated every 25 cm (half a density cell)
MIN_SPEED, MAX_SPEED = 0.4, 2.2


class LevelTracker:
    """A level over time (people in a queue, people inside): exact time averages, maximum and per-minute means."""

    def __init__(self, horizon_s: float, warmup_s: float):
        self.horizon = horizon_s
        self.warmup = warmup_s
        self.n_min = max(1, int(math.ceil(horizon_s / 60.0)))
        self.minute_area = [0.0] * self.n_min
        self.value = 0.0
        self.t = 0.0
        self.area = 0.0
        self.max = 0.0

    def add(self, t: float, delta: float) -> None:
        self._advance(t)
        self.value += delta
        if t >= self.warmup and self.value > self.max:
            self.max = self.value

    def _advance(self, t: float) -> None:
        t = min(t, self.horizon)
        if t <= self.t:
            return
        v = self.value
        if v:
            a = self.t
            while a < t:
                m = int(a // 60.0)
                b = min(t, (m + 1) * 60.0)
                self.minute_area[min(m, self.n_min - 1)] += v * (b - a)
                a = b
            lo = max(self.t, self.warmup)
            if t > lo:
                self.area += v * (t - lo)
        if self.t < self.warmup <= t and v > self.max:
            self.max = v
        self.t = t

    def finalize(self, t_end: float) -> None:
        self._advance(t_end)

    def mean(self, t_end: float) -> float:
        span = t_end - self.warmup
        return self.area / span if span > 0 else 0.0

    def minute_means(self, t_end: float) -> list[float]:
        out = []
        for m, a in enumerate(self.minute_area):
            secs = min(60.0, max(0.0, t_end - m * 60.0))
            out.append(round(a / secs, 3) if secs > 0 else 0.0)
        return out


class WeightedSamples:
    """Values with weights (usually people), e.g. waits of groups of different sizes."""

    def __init__(self) -> None:
        self.values: list[float] = []
        self.weights: list[float] = []

    def add(self, value: float, weight: float = 1.0) -> None:
        if weight > 0 and math.isfinite(value):
            self.values.append(float(value))
            self.weights.append(float(weight))

    @property
    def total(self) -> float:
        return sum(self.weights)

    def mean(self) -> float | None:
        w = self.total
        return sum(v * x for v, x in zip(self.values, self.weights)) / w if w > 0 else None

    def quantile(self, q: float) -> float | None:
        if not self.values:
            return None
        pairs = sorted(zip(self.values, self.weights))
        target = q * self.total
        acc = 0.0
        for v, w in pairs:
            acc += w
            if acc >= target - 1e-9:
                return v
        return pairs[-1][0]

    def max(self) -> float | None:
        return max(self.values) if self.values else None


@dataclass(eq=False)
class Agent:
    """A group of people moving together (or one staff member, or a warehouse order's picker)."""

    id: int
    t_arrival: float
    size: int
    speed: float
    node: int = -1
    walk_m: float = 0.0
    inside: bool = False


class StaffPool:
    """Servers of one staff role on a SimPy ``PriorityResource``.

    ``schedule`` gives staff on duty over time (minutes); each staff member provides ``per_staff`` servers (e.g. a
    barista working on 2 orders at once), capped at ``max_servers`` (e.g. tills or desks available). When fewer
    staff are on duty, the surplus servers leave as soon as they finish their current customer (a higher-priority
    "off duty" request holds them) and come back when the next shift starts.
    """

    def __init__(self, rt: "SimRuntime", name: str, schedule: list[tuple[float, float, int]], per_staff: int = 1,
                 max_servers: int | None = None):
        self.rt = rt
        self.name = name
        servers: list[tuple[float, float, int]] = []
        for a, b, n in schedule:
            k = n * per_staff
            if max_servers is not None:
                k = min(k, max_servers)
            servers.append((a * 60.0, b * 60.0, k))
        self.servers = servers
        self.capacity = max((k for *_, k in servers), default=0)
        cap = max(1, self.capacity)
        self.res = simpy.PriorityResource(rt.env, capacity=cap)
        for idx in range(cap):
            off: list[tuple[float, float]] = []
            for a, b, k in servers:
                if idx >= k:
                    if off and abs(off[-1][1] - a) < 1e-9:
                        off[-1] = (off[-1][0], b)
                    else:
                        off.append((a, b))
            for a, b in off:
                rt.env.process(self._off_duty(a, b))
        lo, hi = rt.warmup_s, rt.horizon_s
        self.available_s = sum(k * max(0.0, min(b, hi) - max(a, lo)) for a, b, k in servers)
        self.busy_s = 0.0
        self.in_service = 0

    def _off_duty(self, a: float, b: float) -> Generator:
        env = self.rt.env
        if a > env.now:
            yield env.timeout(a - env.now)
        req = self.res.request(priority=-1)
        yield req
        if env.now < b:
            yield env.timeout(b - env.now)
        self.res.release(req)

    def servers_at(self, t: float) -> int:
        for a, b, k in self.servers:
            if a <= t < b:
                return k
        return self.servers[-1][2] if self.servers else 0

    def request(self) -> simpy.resources.resource.PriorityRequest:
        return self.res.request(priority=0)

    def start(self) -> float:
        self.in_service += 1
        return self.rt.env.now

    def release(self, req: Any, since: float) -> None:
        self.in_service -= 1
        self.res.release(req)
        self.add_busy(since, self.rt.env.now)

    def add_busy(self, a: float, b: float) -> None:
        lo, hi = max(a, self.rt.warmup_s), min(b, self.rt.horizon_s)
        if hi > lo:
            self.busy_s += hi - lo

    def waiting(self) -> int:
        return sum(1 for r in self.res.queue if r.priority >= 0)

    def utilization_pct(self) -> float | None:
        return round(100.0 * self.busy_s / self.available_s, 2) if self.available_s > 0 else None


class QueueArea:
    """People waiting on fixed spots: a line (queue slots, head first) or a waiting crowd (any spot).

    The first ``n`` people stand on the first ``n`` slots; people beyond the last slot are spread over the last
    ``tail`` slots (a queue spilling over crowds its end). Standing people count on the density grid. With
    ``record_waits``, the time from :meth:`join` to :meth:`leave` (served) is recorded as each person's wait; people
    still waiting at the end of the run are recorded with the time waited so far.
    """

    def __init__(self, rt: "SimRuntime", cells: list[int], level: LevelTracker | None = None,
                 nodes: list[int] | None = None, tail: int = 5, record_waits: bool = True, name: str = ""):
        self.rt = rt
        self.name = name
        self.cells = list(cells)
        self.nodes = list(nodes or [])
        self.level = level
        self.tail = max(1, min(tail, len(self.cells))) if self.cells else 1
        self.record_waits = record_waits
        self.counts = [0] * len(self.cells)
        self.since = [0.0] * len(self.cells)
        self.people = 0
        self.members: dict[int, tuple[Agent, float]] = {}
        self.peak = 0
        self.overflow_peak = 0
        rt.queues.append(self)

    def tail_node(self, default: int) -> int:
        """Node of the first free slot (where a newcomer walks to)."""
        if not self.nodes:
            return default
        return self.nodes[min(self.people, len(self.nodes) - 1)]

    def join(self, agent: Agent) -> None:
        self.members[agent.id] = (agent, self.rt.env.now)
        self._set(self.people + agent.size)

    def leave(self, agent: Agent, served: bool = True) -> float:
        _, t0 = self.members.pop(agent.id)
        waited = self.rt.env.now - t0
        if served and self.record_waits:
            self.rt.record_wait(agent, waited)
        self._set(self.people - agent.size)
        return waited

    def _set(self, n: int) -> None:
        now = self.rt.env.now
        old = self.people
        self.people = n
        if self.level is not None and n != old:
            self.level.add(now, n - old)
        self.peak = max(self.peak, n)
        if not self.cells:
            return
        new = self._spread(n)
        crowd = self.rt.crowd
        for k, (o, w) in enumerate(zip(self.counts, new)):
            if o != w:
                if o:
                    crowd.add_presence(self.cells[k], o, self.since[k], now)
                crowd.shift(self.cells[k], w - o)
                self.counts[k] = w
                self.since[k] = now

    def _spread(self, n: int) -> list[int]:
        s = len(self.cells)
        base = min(n, s)
        out = [1] * base + [0] * (s - base)
        extra = n - s
        if extra > 0:
            self.overflow_peak = max(self.overflow_peak, extra)
            q, r = divmod(extra, self.tail)
            for j in range(self.tail):
                out[s - self.tail + j] += q + (1 if j < r else 0)
        return out

    def close(self, t_end: float) -> None:
        if self.record_waits:
            for agent, t0 in self.members.values():
                self.rt.record_wait(agent, t_end - t0)
        crowd = self.rt.crowd
        for k, c in enumerate(self.counts):
            if c:
                crowd.add_presence(self.cells[k], c, self.since[k], t_end)
                self.since[k] = t_end


class SimRuntime:
    """One seed of one scenario: the SimPy environment plus everything templates share."""

    def __init__(self, geom: SimGeometry, cfg: ScenarioConfig, seed: int):
        self.geom = geom
        self.cfg = cfg
        self.seed = seed
        self.env = simpy.Environment()
        streams = np.random.SeedSequence(seed).spawn(3)
        self.rng_demand, self.rng_agents, self.rng_choice = (np.random.default_rng(s) for s in streams)
        self.horizon_s = float(cfg.duration_min) * 60.0
        self.warmup_s = float(cfg.warmup_min) * 60.0
        self.dist: list[list[float]] = geom.dist.tolist()
        self.crowd = CrowdTracker(geom.density, self.horizon_s)
        self.levels: dict[str, LevelTracker] = {}
        self.queues: list[QueueArea] = []
        self.warnings: list[str] = []
        self.occupancy = self.level("occupancy")
        self.arrived_people = 0
        self.arrived_groups = 0
        self.served_people = 0
        self.served_groups = 0
        self.lost: dict[str, int] = {}
        self.waits = WeightedSamples()
        self.dwell = WeightedSamples()
        self.walked = WeightedSamples()
        self.events = 0
        self.truncated = False
        self.end_s = self.horizon_s
        self._ids = 0
        self._cells: dict[tuple[int, int], list[tuple[int, float]]] = {}

    # -- helpers ------------------------------------------------------------------------------------------------
    def level(self, name: str) -> LevelTracker:
        lv = self.levels.get(name)
        if lv is None:
            lv = self.levels[name] = LevelTracker(self.horizon_s, self.warmup_s)
        return lv

    def warn(self, msg: str) -> None:
        if msg not in self.warnings:
            self.warnings.append(msg)

    def measured(self, t: float) -> bool:
        return t >= self.warmup_s

    @property
    def measured_hours(self) -> float:
        return max(self.end_s - self.warmup_s, 1e-9) / 3600.0

    def next_id(self) -> int:
        self._ids += 1
        return self._ids

    def arrivals(self) -> list[Arrival]:
        return generate_arrivals(self.cfg.demand, self.cfg.duration_min, self.rng_demand)

    def sample_speed(self, rng: np.random.Generator | None = None) -> float:
        v = self.cfg.walking_speed.sample(rng or self.rng_agents)
        return min(MAX_SPEED, max(MIN_SPEED, v))

    def spawn(self, items: Iterable[tuple[float, Any]], start: Callable[[Any], Generator]) -> None:
        """Start ``start(item)`` at each item's time (seconds), in order."""
        env = self.env

        def feeder() -> Generator:
            for t, item in items:
                if t > env.now:
                    yield env.timeout(t - env.now)
                env.process(start(item))

        env.process(feeder())

    # -- people -------------------------------------------------------------------------------------------------
    def arrive(self, agent: Agent, enter: bool = True) -> None:
        """Count an arrival; ``enter`` puts the group inside (balking groups never enter)."""
        if self.measured(agent.t_arrival):
            self.arrived_people += agent.size
            self.arrived_groups += 1
        if enter:
            self.enter(agent)

    def enter(self, agent: Agent) -> None:
        if not agent.inside:
            agent.inside = True
            self.occupancy.add(self.env.now, agent.size)

    def served(self, agent: Agent) -> None:
        """The template's service is complete for this group (counts toward throughput)."""
        if self.measured(self.env.now):
            self.served_people += agent.size
            self.served_groups += 1

    def leave(self, agent: Agent) -> None:
        """The group leaves after being served: time in venue and walking distance are recorded."""
        if agent.inside:
            agent.inside = False
            self.occupancy.add(self.env.now, -agent.size)
        if self.measured(agent.t_arrival):
            self.dwell.add((self.env.now - agent.t_arrival) / 60.0, agent.size)
            self.walked.add(agent.walk_m, agent.size)

    def lose(self, agent: Agent, reason: str) -> None:
        """The group gives up (balked, reneged, no seat, ...); counted as lost people."""
        if agent.inside:
            agent.inside = False
            self.occupancy.add(self.env.now, -agent.size)
        if self.measured(agent.t_arrival):
            self.lost[reason] = self.lost.get(reason, 0) + agent.size

    def record_wait(self, agent: Agent, seconds: float) -> None:
        if self.measured(agent.t_arrival):
            self.waits.add(seconds / 60.0, agent.size)

    # -- space --------------------------------------------------------------------------------------------------
    def departure_from(self, node: int) -> int:
        """Nearest way out for customers (they leave the way they came in)."""
        row = self.dist[node]
        return min(self.geom.departures, key=lambda d: row[d])

    def walk(self, agent: Agent, to: int) -> simpy.events.Timeout:
        """Walk ``agent`` from its current node to ``to``; returns the SimPy timeout to ``yield``."""
        a = agent.node
        agent.node = to
        if a < 0 or a == to:
            return self.env.timeout(0.0)
        d = self.dist[a][to]
        if not math.isfinite(d):
            (x0, y0), (x1, y1) = self.geom.node_pos[a], self.geom.node_pos[to]
            d = 1.5 * math.hypot(x1 - x0, y1 - y0)
            self.warn("Some walks had no path on the plan and used 1.5 × the straight-line distance.")
        duration = self.crowd.walk(self._path_cells(a, to, d), self.env.now, agent.speed, agent.size)
        agent.walk_m += d
        return self.env.timeout(duration)

    def _path_cells(self, a: int, b: int, total: float) -> list[tuple[int, float]]:
        key = (a, b)
        hit = self._cells.get(key)
        if hit is not None:
            return hit
        pts = self.geom.path(a, b)
        grid = self.geom.density
        seq: list[list[float]] = []
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            seg = math.hypot(x1 - x0, y1 - y0)
            n = max(1, int(math.ceil(seg / PATH_SAMPLE_M)))
            for k in range(n):
                t = (k + 0.5) / n
                cell = grid.cell_of(x0 + t * (x1 - x0), y0 + t * (y1 - y0))
                if seq and seq[-1][0] == cell:
                    seq[-1][1] += seg / n
                else:
                    seq.append([cell, seg / n])
        poly = sum(length for _, length in seq)
        if poly <= 0:
            out = [(self.geom.node_cell[b], total)] if total > 0 else []
        else:
            scale = total / poly
            out = [(int(c), length * scale) for c, length in seq]
        self._cells[key] = out
        return out

    def stand(self, node: int, persons: int) -> int:
        return self.crowd.stand(self.geom.node_cell[node], persons, self.env.now)

    def stand_at(self, xy: tuple[float, float], persons: int) -> int:
        return self.crowd.stand(self.geom.density.cell_of(*xy), persons, self.env.now)

    def unstand(self, token: int) -> None:
        self.crowd.leave(token, self.env.now)

    def queue_for(self, station: Station, level: LevelTracker | None = None, record_waits: bool = True
                  ) -> QueueArea:
        cells = [self.geom.node_cell[n] for n in station.slots]
        return QueueArea(self, cells, level=level, nodes=station.slots, record_waits=record_waits,
                         name=station.label)

    def crowd_area(self, spots: list[tuple[float, float]], level: LevelTracker | None = None) -> QueueArea:
        """People standing anywhere on ``spots`` (nearest spots first; extra people spread over all spots)."""
        cells = [self.geom.density.cell_of(x, y) for x, y in spots]
        return QueueArea(self, cells, level=level, tail=len(cells), record_waits=False)

    def service_area(self, station: Station) -> QueueArea:
        """Where customers being served at ``station`` stand."""
        return self.crowd_area(station.service_spots or [self.geom.node_pos[station.node]])

    def staff(self, role: str, per_staff: int = 1, max_servers: int | None = None) -> StaffPool:
        return StaffPool(self, role, self.cfg.staffing.schedule(role, self.cfg.duration_min), per_staff,
                         max_servers)

    def fixed_servers(self, name: str, servers: int) -> StaffPool:
        return StaffPool(self, name, [(0.0, self.cfg.duration_min, servers)])

    # -- run ----------------------------------------------------------------------------------------------------
    def run(self) -> None:
        env = self.env
        until = self.horizon_s
        max_events = self.cfg.max_events
        t_wall = time.perf_counter()
        n = 0
        while env.peek() < until:
            env.step()
            n += 1
            if n >= max_events:
                self.truncated = True
                self.warn(f"Run stopped after {max_events:,} simulation events (max_events); results cover "
                          f"{env.now / 60:.0f} of {until / 60:.0f} minutes.")
                break
            if not n & 0x3FFF and time.perf_counter() - t_wall > WALL_LIMIT_S:
                self.truncated = True
                self.warn(f"Run stopped after {WALL_LIMIT_S:.0f} s of computing time; results cover "
                          f"{env.now / 60:.0f} of {until / 60:.0f} minutes.")
                break
        self.events = n
        self.end_s = until if not self.truncated else max(env.now, self.warmup_s + 60.0)
        for q in self.queues:
            q.close(self.end_s)
        for lv in self.levels.values():
            lv.finalize(self.end_s)
        self.crowd.close(self.end_s)
