"""Warehouse order picking (DT-FR-60, P2).

Step by step:

1. Orders arrive following the demand profile (each arrival is one order; group sizes are ignored). Each order has
   ``lines`` order lines; each line is at a random pick location (rack or shelving side), weighted by its pick
   faces.
2. A free picker takes the oldest waiting order (with ``batch_size`` > 1, up to that many waiting orders at once),
   walks from the packing area to the pick locations — always the nearest unvisited location next (nearest-
   neighbour pick path over walking distances) — spends the ``pick`` time per line there, and walks back.
3. At the packing area the order waits for a packing station: packers on duty, at most one per packing station.
   Packing takes ``pack`` per order plus ``pack_line`` per line.
4. KPIs: orders and lines per hour, order cycle time (arrival → packed), walking metres per order, picker and
   packer utilisation, backlog at the end. Pickers walking in the same aisle slow each other down (Weidmann).
"""
from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass, field

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from ...schemas.layout import Layout
from ..geometry import GeometryOptions, SimGeometry
from ..geometry import StationRequest as SR
from ..runtime import Agent, LevelTracker, SimRuntime, StaffPool, WeightedSamples
from ..schemas import DemandProfile, Distribution, ScenarioConfig, SimulationResult, Staffing
from .base import CROWD_KPIS, ENTRANCE_MESSAGE, KpiSpec, Template, has_entrance, roles_present, utilization_kpi
from .cafe import CROWD_NOTE, WALKING_NOTE, _r, _staff

PICK_CATEGORIES = ("rack", "shelf")


class WarehouseParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    batch_size: int = Field(1, ge=1, le=50, description="Orders a picker collects in one trip (1 = one order at a "
                                                         "time).")


@dataclass(eq=False)
class Order(Agent):
    lines: list[int] = field(default_factory=list)          # pick-location node per line
    pick_s: list[float] = field(default_factory=list)       # pick time per line
    spot_u: list[float] = field(default_factory=list)       # where along the rack face each line is picked
    pack_s: float = 0.0
    picked: object | None = None                            # SimPy event: picking of its batch finished
    taken_by: int | None = None
    t_pick_start: float | None = None


@dataclass
class _State:
    p: WarehouseParams
    queue: LevelTracker
    pack_queue: LevelTracker
    wip: LevelTracker
    pickers: StaffPool
    packers: StaffPool
    depot: int
    pack_area: object = None
    waiting: list[Order] = field(default_factory=list)
    spots: dict[int, list[tuple[float, float]]] = field(default_factory=dict)
    completed: int = 0
    lines_done: int = 0
    cycle: WeightedSamples = field(default_factory=WeightedSamples)
    pick_wait: WeightedSamples = field(default_factory=WeightedSamples)
    walk: WeightedSamples = field(default_factory=WeightedSamples)
    in_system: int = 0
    trips: int = 0


class WarehousePickingTemplate(Template):
    id = "warehouse_picking"
    name = "Warehouse order picking"
    description = ("Orders arrive, pickers walk nearest-neighbour pick paths through the racks and packers pack them. "
                   "Shows orders per hour, cycle time, walking per order, picker and packer load and aisle "
                   "congestion.")
    space_types = ("warehouse",)
    Params = WarehouseParams
    service_keys = {
        "lines": "Order lines per order.",
        "pick": "Time to pick one line at the shelf (reach, scan, place).",
        "pack": "Packing time per order.",
        "pack_line": "Extra packing time per order line.",
    }
    staff_roles = {"picker": "Pick orders, one trip at a time.",
                   "packer": "Pack orders; at most one per packing station."}
    primary_role = "picker"
    primary_service = "pick"
    calibration_map = {"avg_queue_length": "avg_queue_len", "avg_wait_min": "avg_wait_min",
                       "avg_dwell_min": "cycle_time_avg_min", "throughput_per_h": "throughput_per_h"}

    def default_config(self) -> ScenarioConfig:
        return ScenarioConfig(
            template=self.id,
            name="Day shift",
            duration_min=180,
            warmup_min=15,
            demand=DemandProfile.rate_table([(0, 180, 60)], start_time="08:00", group_size={1: 1.0},
                                            label="60 orders per hour"),
            staffing=Staffing(counts={"picker": 4, "packer": 2}),
            service={
                "lines": Distribution.lognormal(4, 3, "count", cap=40),
                "pick": Distribution.uniform(10, 20, "s"),
                "pack": Distribution.uniform(45, 90, "s"),
                "pack_line": Distribution.fixed(8, "s"),
            },
            walking_speed=Distribution.normal(1.0, 0.1, "m/s", cap=1.6),
            params=WarehouseParams().model_dump(),
        )

    def validate_layout(self, layout: Layout, config: ScenarioConfig | None = None) -> list[str]:
        problems = []
        if not any(o.category in PICK_CATEGORIES for o in layout.objects):
            problems.append("Warehouse picking needs racks or shelving with pick faces.")
        roles = roles_present(layout)
        if "packing" not in roles and "dock" not in roles and not any(z.kind == "packing" for z in layout.zones):
            problems.append("Warehouse picking needs a packing station (a counter tagged packing, a Packing key "
                            "point or a packing zone).")
        if not has_entrance(layout):
            problems.append(ENTRANCE_MESSAGE)
        return problems

    def validate_geometry(self, geom: SimGeometry) -> list[str]:
        out = []
        if not geom.locations:
            out.append("Warehouse picking needs racks or shelving that pickers can reach.")
        if geom.depot is None:
            out.append("Warehouse picking needs a packing station that can be reached from the entrance.")
        return out

    def validate_config(self, cfg: ScenarioConfig) -> list[str]:
        out = []
        if cfg.staffing.max_count("picker", cfg.duration_min) == 0:
            out.append("Warehouse picking needs at least one picker (staffing.picker).")
        if cfg.staffing.max_count("packer", cfg.duration_min) == 0:
            out.append("Warehouse picking needs at least one packer (staffing.packer).")
        return out

    def geometry_options(self, cfg: ScenarioConfig) -> GeometryOptions:
        return GeometryOptions(stations=(SR("packing", ("packing",), "Packing", bank=True),),
                               approach_from="interior", locations="pick", depot=True)

    # -- model ------------------------------------------------------------------------------------------------
    def setup(self, rt: SimRuntime) -> _State:
        cfg = rt.cfg
        p: WarehouseParams = self.params(cfg)
        geom = rt.geom
        packing = geom.station("packing")
        stations = packing.servers if packing is not None else 1
        assert geom.depot is not None
        st = _State(p=p, queue=rt.level("queue"), pack_queue=rt.level("packing_queue"), wip=rt.occupancy,
                    pickers=rt.staff("picker"), packers=rt.staff("packer", max_servers=stations), depot=geom.depot)
        for loc in geom.locations:
            st.spots.setdefault(loc.node, loc.spots or [geom.node_pos[loc.node]])
        st.pack_area = rt.service_area(packing) if packing is not None else rt.crowd_area([geom.node_pos[st.depot]])
        if cfg.staffing.max_count("packer", cfg.duration_min) > stations:
            rt.warn(f"More packers than packing stations ({stations}); extra packers are not used.")
        svc = cfg.service
        rng = rt.rng_agents
        faces = np.asarray([loc.faces for loc in geom.locations], dtype=float)
        cum = np.cumsum(faces / faces.sum())
        nodes = [loc.node for loc in geom.locations]
        orders = []
        for a in rt.arrivals():
            n = svc["lines"].sample_count(rng, 1)
            o = Order(id=rt.next_id(), t_arrival=a.t_s, size=1, speed=rt.sample_speed(),
                      pick_s=[svc["pick"].sample_seconds(rng) for _ in range(n)],
                      pack_s=svc["pack"].sample_seconds(rng) + n * svc["pack_line"].sample_seconds(rng))
            u = rt.rng_choice.random(n)
            o.lines = [nodes[min(int(np.searchsorted(cum, x, side="right")), len(nodes) - 1)] for x in u]
            o.spot_u = [float(x) for x in rt.rng_choice.random(n)]
            orders.append(o)
        rt.spawn(((o.t_arrival, o) for o in orders), lambda o: self._order(rt, st, o))
        return st

    def _route(self, rt: SimRuntime, start: int, stops: list[int]) -> list[int]:
        todo = list(dict.fromkeys(stops))
        route, cur = [], start
        while todo:
            row = rt.dist[cur]
            nxt = min(todo, key=lambda n: (row[n], n))
            todo.remove(nxt)
            route.append(nxt)
            cur = nxt
        return route

    def _order(self, rt: SimRuntime, st: _State, o: Order) -> Generator:
        env = rt.env
        o.picked = env.event()
        o.node = st.depot
        st.in_system += 1
        st.wip.add(env.now, 1)
        st.queue.add(env.now, 1)
        st.waiting.append(o)
        req = st.pickers.request()
        yield req | o.picked  # type: ignore[operator]
        if o.taken_by is not None and o.taken_by != o.id:
            # collected by another picker's batch: give this picker back and wait for that trip
            if req.triggered:
                st.pickers.res.release(req)
            else:
                req.cancel()
            yield o.picked
        else:
            yield from self._pick_trip(rt, st, o, req)
        st.pack_queue.add(env.now, 1)
        preq = st.packers.request()
        yield preq
        st.pack_queue.add(env.now, -1)
        since = st.packers.start()
        st.pack_area.join(o)  # type: ignore[attr-defined]
        yield env.timeout(o.pack_s)
        st.pack_area.leave(o, served=False)  # type: ignore[attr-defined]
        st.packers.release(preq, since)
        st.in_system -= 1
        st.wip.add(env.now, -1)
        if rt.measured(env.now):
            st.completed += 1
            st.lines_done += len(o.lines)
        if rt.measured(o.t_arrival):
            st.cycle.add((env.now - o.t_arrival) / 60.0)

    def _pick_trip(self, rt: SimRuntime, st: _State, o: Order, req: object) -> Generator:
        env = rt.env
        batch = [o]
        o.taken_by = o.id
        st.waiting.remove(o)
        for other in list(st.waiting):
            if len(batch) >= st.p.batch_size:
                break
            if other.taken_by is None:
                other.taken_by = o.id
                st.waiting.remove(other)
                batch.append(other)
        now = env.now
        st.queue.add(now, -len(batch))
        for b in batch:
            b.t_pick_start = now
            if rt.measured(b.t_arrival):
                st.pick_wait.add((now - b.t_arrival) / 60.0)
        since = st.pickers.start()
        picker = Agent(id=rt.next_id(), t_arrival=now, size=1, speed=o.speed, node=st.depot)
        lines_at: dict[int, float] = {}
        spot_at: dict[int, float] = {}
        for b in batch:
            for node, t, u in zip(b.lines, b.pick_s, b.spot_u):
                lines_at[node] = lines_at.get(node, 0.0) + t
                spot_at.setdefault(node, u)
        for node in self._route(rt, st.depot, list(lines_at)):
            yield rt.walk(picker, node)
            spots = st.spots[node]
            token = rt.stand_at(spots[min(int(spot_at[node] * len(spots)), len(spots) - 1)], 1)
            yield env.timeout(lines_at[node])
            rt.unstand(token)
        yield rt.walk(picker, st.depot)
        st.pickers.release(req, since)
        if rt.measured(since):
            st.trips += 1
            for b in batch:
                st.walk.add(picker.walk_m / len(batch))
        for b in batch:
            if b is not o:
                b.picked.succeed()  # type: ignore[union-attr]

    # -- results ------------------------------------------------------------------------------------------------
    def kpi_specs(self, cfg: ScenarioConfig) -> dict[str, KpiSpec]:
        specs = {
            "throughput_per_h": KpiSpec("Orders per hour", "orders/h", True, "Orders packed per hour (after the "
                                                                             "warm-up)."),
            "orders_completed": KpiSpec("Orders completed", "orders", True, "Orders packed."),
            "lines_per_h": KpiSpec("Lines per hour", "lines/h", True, "Order lines picked and packed per hour."),
            "cycle_time_avg_min": KpiSpec("Order cycle time", "min", False, "Average time from order arrival to "
                                                                            "packed."),
            "cycle_time_p90_min": KpiSpec("Cycle time, 90th percentile", "min", False, "9 in 10 orders were "
                                                                                       "packed faster than this."),
            "avg_wait_min": KpiSpec("Wait for a picker", "min", False, "Average time an order waits before its pick "
                                                                       "trip starts."),
            "avg_queue_len": KpiSpec("Orders waiting to be picked", "orders", False, "Time average."),
            "max_queue_len": KpiSpec("Most orders waiting to be picked", "orders", False, "Peak backlog."),
            "pack_queue_avg": KpiSpec("Orders waiting to be packed", "orders", False, "Time average."),
            "walk_m_per_order": KpiSpec("Walking per order", "m", False, "Picker metres per order (round trip)."),
            "walk_m_per_line": KpiSpec("Walking per line", "m", False, "Picker metres per order line."),
            "backlog_end": KpiSpec("Orders unfinished at the end", "orders", False,
                                   "Orders not yet packed when the scenario ends."),
            "peak_occupancy": KpiSpec("Most orders in progress", "orders", None, "Most orders in the system at "
                                                                                 "once."),
        }
        specs.update(utilization_kpi("picker", "Share of picker time spent on pick trips."))
        specs.update(utilization_kpi("packer", "Share of packing station time in use."))
        specs.update(CROWD_KPIS)
        return specs

    def collect(self, rt: SimRuntime, st: _State) -> dict[str, float | None]:
        end = rt.end_s
        h = rt.measured_hours
        walk = st.walk.mean()
        lines = st.lines_done / st.completed if st.completed else None
        return {
            "throughput_per_h": _r(st.completed / h),
            "orders_completed": float(st.completed),
            "lines_per_h": _r(st.lines_done / h),
            "cycle_time_avg_min": _r(st.cycle.mean()),
            "cycle_time_p90_min": _r(st.cycle.quantile(0.9)),
            "avg_wait_min": _r(st.pick_wait.mean()),
            "avg_queue_len": _r(st.queue.mean(end)),
            "max_queue_len": float(st.queue.max),
            "pack_queue_avg": _r(st.pack_queue.mean(end)),
            "walk_m_per_order": _r(walk),
            "walk_m_per_line": _r(walk / lines) if walk is not None and lines else None,
            "backlog_end": float(st.in_system),
            "peak_occupancy": float(st.wip.max),
            "utilization_picker": st.pickers.utilization_pct(),
            "utilization_packer": st.packers.utilization_pct(),
        }

    def series(self, rt: SimRuntime, st: _State) -> dict[str, list[float]]:
        end = rt.end_s
        return {"queue_length": st.queue.minute_means(end), "occupancy": st.wip.minute_means(end),
                "packing_queue": st.pack_queue.minute_means(end)}

    def series_specs(self, cfg: ScenarioConfig) -> dict[str, tuple[str, str]]:
        return {"queue_length": ("Orders waiting for a picker", "orders"),
                "occupancy": ("Orders in progress", "orders"),
                "packing_queue": ("Orders waiting to be packed", "orders"),
                "crowd_density": ("Highest aisle density", "p/m²")}

    def assumptions(self, cfg: ScenarioConfig) -> list[str]:
        p = self.params(cfg)
        s = cfg.service
        return [
            f"Demand: {cfg.demand.describe().replace('People', 'Orders')} (each arrival is one order).",
            f"Staff: {_staff(cfg.staffing, 'picker', cfg)} picker(s), {_staff(cfg.staffing, 'packer', cfg)} "
            f"packer(s) (at most one per packing station).",
            f"Each order has {s['lines'].describe()} lines at random pick locations (weighted by pick faces); "
            f"picking takes {s['pick'].describe()} per line.",
            f"A picker takes up to {p.batch_size} waiting order(s) per trip (oldest first), walks from the packing "
            f"area always to the nearest unvisited pick location, and walks back.",
            f"Packing: {s['pack'].describe()} per order + {s['pack_line'].describe()} per line.",
            WALKING_NOTE.format(speed=cfg.walking_speed.describe()),
            CROWD_NOTE,
        ] + ([f"The first {cfg.warmup_min:g} minutes are warm-up and not counted in the KPIs."]
             if cfg.warmup_min > 0 else [])

    def evacuation_occupants(self, result: SimulationResult) -> int:
        cfg = result.config
        return sum(cfg.staffing.max_count(r, cfg.duration_min) for r in self.staff_roles)
