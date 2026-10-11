"""Café / restaurant service (DT-FR-60).

Counter service (default), step by step:

1. Groups arrive at the entrance following the demand profile. If more than ``balk_queue_length`` people are
   already queuing to order, the group does not join (lost: *balked*).
2. They walk to the end of the order queue and wait for a cashier. A group that has waited longer than its
   patience leaves (lost: *reneged*).
3. Ordering and paying takes the ``order`` time (+ ``extra_person_order_s`` per extra person).
4. The order goes to the baristas/kitchen: each barista prepares up to ``orders_per_barista`` orders at once, each
   taking the ``prep`` time (+ ``extra_person_prep_s`` per extra person). The group waits at the pickup counter.
5. Takeaway groups (``takeaway_share``) leave with their order. Dine-in groups take the smallest free table that
   fits them (sharing only big communal tables or bar seating). With no table free they wait up to
   ``wait_for_table_min`` and otherwise leave (lost: *no seat* — they did order, so they count as served).
6. Seated groups stay for the ``dwell`` time, then walk out the way they came in.

Table service (``service_mode="table"``): dine-in groups are seated first (waiting at the door up to
``wait_for_table_min``), a waiter walks from the kitchen pass to take the order (``table_order`` time) and walks
back; when the order is ready a waiter brings it (``deliver_s``). Waiter walking is reported as staff walking
distance. Takeaway customers still order at the counter.
"""
from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ...schemas.layout import Layout
from ..geometry import GeometryOptions, Station
from ..geometry import StationRequest as SR
from ..runtime import Agent, LevelTracker, QueueArea, SimRuntime, StaffPool, WeightedSamples
from ..schemas import DemandProfile, Distribution, ScenarioConfig, SimulationResult, Staffing
from .base import (
    CROWD_KPIS, ENTRANCE_MESSAGE, KpiSpec, SeatManager, Template, common_customer_values, customer_kpis,
    has_entrance, lost_kpis, roles_present, seat_count, utilization_kpi,
)

NEEDS = "Café service needs a counter or cashier (service point) and seats"


class CafeParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_mode: Literal["counter", "table"] = Field(
        "counter", description="counter: order and collect at the counter, then find a seat; table: dine-in groups "
                               "are seated first and waiters take and bring the order.")
    takeaway_share: float = Field(0.3, ge=0, le=1, description="Share of groups that take their order away.")
    balk_queue_length: int = Field(8, ge=0, le=10_000, description="A group does not join the order queue when "
                                                                   "more than this many people are already waiting.")
    orders_per_barista: int = Field(2, ge=1, le=10, description="Orders one barista/cook prepares at the same time.")
    extra_person_order_s: float = Field(10.0, ge=0, le=600, description="Extra ordering time per extra person.")
    extra_person_prep_s: float = Field(20.0, ge=0, le=1200, description="Extra preparation time per extra person.")
    share_min_table_seats: int = Field(4, ge=1, le=1000, description="When no empty table fits, a group may share "
                                                                     "a table with at least this many seats.")
    wait_for_table_min: float = Field(0.0, ge=0, le=240, description="How long a dine-in group waits for a table "
                                                                     "before leaving.")
    deliver_s: float = Field(20.0, ge=0, le=600, description="Table service: time to serve an order at the table.")


@dataclass(eq=False)
class CafeGroup(Agent):
    takeaway: bool = False
    order_s: float = 0.0
    prep_s: float = 0.0
    dwell_s: float = 0.0
    patience_s: float = 0.0
    table_order_s: float = 0.0
    entrance: int = 0


@dataclass
class _State:
    p: CafeParams
    order: Station
    pickup: Station
    queue: LevelTracker
    seated: LevelTracker
    order_q: QueueArea
    order_area: QueueArea
    pickup_area: QueueArea
    door_q: QueueArea
    cashiers: StaffPool
    prep: StaffPool
    waiters: StaffPool | None
    seats: SeatManager
    base: int
    staff_speed: float
    ready_wait: WeightedSamples = field(default_factory=WeightedSamples)
    staff_walk_m: float = 0.0
    table_orders: int = 0


class CafeServiceTemplate(Template):
    id = "cafe_service"
    name = "Café / restaurant service"
    description = ("Customers order at the counter (or are served at the table), wait for drinks/food, and either "
                   "take away or find a table. Shows queues, waits, lost customers, seat use and staff load.")
    space_types = ("cafe", "restaurant")
    Params = CafeParams
    service_keys = {
        "order": "Time at the till to order and pay, per group.",
        "prep": "Time to prepare one order.",
        "dwell": "Time a dine-in group stays seated after getting its order.",
        "patience": "Longest a group waits in the order queue before leaving.",
        "table_order": "Table service: time for a waiter to take an order at the table.",
    }
    staff_roles = {
        "cashier": "Takes orders and payment at the till (one shared queue).",
        "barista": "Prepares orders (drinks/food); each works on orders_per_barista orders at once.",
        "waiter": "Table service only: takes orders at the table and brings them.",
    }
    lost_reasons = {
        "balked": "Did not join because the order queue was too long.",
        "reneged": "Left the order queue after waiting longer than their patience.",
        "no_seat": "Ordered but left because no table fitting the group was free.",
    }
    primary_role = "cashier"
    primary_service = "order"

    def default_config(self) -> ScenarioConfig:
        return ScenarioConfig(
            template=self.id,
            name="Weekday morning rush",
            duration_min=180,
            demand=DemandProfile.rate_table([(0, 60, 35), (60, 120, 55), (120, 180, 35)], start_time="07:00",
                                            group_size={1: 0.4, 2: 0.35, 3: 0.15, 4: 0.1},
                                            label="07:00–10:00, peak 08:00–09:00"),
            staffing=Staffing(counts={"cashier": 1, "barista": 2, "waiter": 0}),
            service={
                "order": Distribution.uniform(45, 90, "s"),
                "prep": Distribution.uniform(2, 4, "min"),
                "dwell": Distribution.lognormal(35, 15, "min", cap=180),
                "patience": Distribution.triangular(5, 10, 15, "min"),
                "table_order": Distribution.uniform(60, 120, "s"),
            },
            params=CafeParams().model_dump(),
        )

    def validate_layout(self, layout: Layout, config: ScenarioConfig | None = None) -> list[str]:
        problems = []
        takeaway_only = False
        if config is not None:
            takeaway_only = float(config.params.get("takeaway_share", 0.3)) >= 1.0
        roles = roles_present(layout)
        has_service = any(r in roles for r in ("cashier", "counter", "bar", "checkout"))
        seats = seat_count(layout)
        if not has_service and not seats and not takeaway_only:
            problems.append(f"{NEEDS}: no counter, cashier or seats were found.")
        elif not has_service:
            problems.append(f"{NEEDS}: add a counter or a Cashier / POS counter (or an Order point key point).")
        elif not seats and not takeaway_only:
            problems.append(f"{NEEDS}: add tables with chairs, sofas or stools (or set takeaway_share to 1).")
        if not has_entrance(layout):
            problems.append(ENTRANCE_MESSAGE)
        return problems

    def validate_config(self, cfg: ScenarioConfig) -> list[str]:
        p = self.params(cfg)
        out = []
        d = cfg.duration_min
        if cfg.staffing.max_count("cashier", d) == 0 and (p.service_mode == "counter" or p.takeaway_share > 0):
            out.append("Café service needs at least one cashier (staffing.cashier).")
        if cfg.staffing.max_count("barista", d) == 0:
            out.append("Café service needs at least one barista or cook to prepare orders (staffing.barista).")
        if p.service_mode == "table" and cfg.staffing.max_count("waiter", d) == 0:
            out.append("Table service needs at least one waiter (staffing.waiter).")
        return out

    def geometry_options(self, cfg: ScenarioConfig) -> GeometryOptions:
        return GeometryOptions(
            stations=(
                SR("order", ("cashier", "counter", "bar", "checkout"), "Order counter", queue=True, bank=True,
                   required_message=f"{NEEDS}: no counter or cashier can be reached from the entrance."),
                SR("pickup", ("bar", "counter", "cashier"), "Pickup counter", waiting_area=True, bank=True),
            ),
            seats=True, kitchen=True,
        )

    # -- model ------------------------------------------------------------------------------------------------
    def setup(self, rt: SimRuntime) -> _State:
        cfg = rt.cfg
        p: CafeParams = self.params(cfg)
        geom = rt.geom
        order = geom.station("order")
        assert order is not None
        pickup = geom.station("pickup") or order
        queue = rt.level("queue")
        seats = SeatManager(rt, geom.seat_groups, p.share_min_table_seats)
        if not geom.seat_groups and p.takeaway_share < 1:
            rt.warn("There are no reachable seats: every dine-in group will be lost (no seat).")
        cashier_servers = cfg.staffing.max_count("cashier", cfg.duration_min)
        if order.servers and cashier_servers > 2 * order.servers:
            rt.warn(f"{cashier_servers} cashiers share {order.servers} till(s); the model lets each cashier serve "
                    f"from the shared queue.")
        st = _State(
            p=p, order=order, pickup=pickup, queue=queue, seated=rt.level("seated"),
            order_q=rt.queue_for(order, level=queue),
            order_area=rt.service_area(order),
            pickup_area=rt.crowd_area(pickup.spots or [geom.node_pos[pickup.node]]),
            door_q=QueueArea(rt, [geom.node_cell[geom.entrances[0]]], level=queue, record_waits=False,
                             name="table waitlist"),
            cashiers=rt.staff("cashier"),
            prep=rt.staff("barista", per_staff=p.orders_per_barista),
            waiters=rt.staff("waiter") if p.service_mode == "table" else None,
            seats=seats,
            base=geom.kitchen if geom.kitchen is not None else pickup.node,
            staff_speed=1.2,
        )
        svc = cfg.service
        rng = rt.rng_agents
        groups: list[CafeGroup] = []
        n_ent = len(geom.entrances)
        for a in rt.arrivals():
            extra = a.size - 1
            g = CafeGroup(id=rt.next_id(), t_arrival=a.t_s, size=a.size, speed=rt.sample_speed(),
                          takeaway=bool(rng.random() < p.takeaway_share),
                          order_s=svc["order"].sample_seconds(rng) + p.extra_person_order_s * extra,
                          prep_s=svc["prep"].sample_seconds(rng) + p.extra_person_prep_s * extra,
                          dwell_s=svc["dwell"].sample_seconds(rng),
                          patience_s=svc["patience"].sample_seconds(rng),
                          table_order_s=svc["table_order"].sample_seconds(rng),
                          entrance=geom.entrances[min(int(rng.random() * n_ent), n_ent - 1)])
            groups.append(g)
        proc = self._table_group if p.service_mode == "table" else self._counter_group
        rt.spawn(((g.t_arrival, g) for g in groups), lambda g: proc(rt, st, g))
        return st

    def _counter_group(self, rt: SimRuntime, st: _State, g: CafeGroup) -> Generator:
        env = rt.env
        g.node = g.entrance
        if st.order_q.people > st.p.balk_queue_length:
            rt.arrive(g, enter=False)
            rt.lose(g, "balked")
            return
        rt.arrive(g)
        yield rt.walk(g, st.order_q.tail_node(st.order.node))
        st.order_q.join(g)
        req = st.cashiers.request()
        yield req | env.timeout(g.patience_s)
        if not req.triggered:
            req.cancel()
            st.order_q.leave(g, served=False)
            yield rt.walk(g, rt.departure_from(g.node))
            rt.lose(g, "reneged")
            return
        st.order_q.leave(g)
        g.node = st.order.node
        since = st.cashiers.start()
        st.order_area.join(g)
        yield env.timeout(g.order_s)
        st.cashiers.release(req, since)
        st.order_area.leave(g, served=False)
        t_paid = env.now
        ready = env.process(self._prepare(rt, st, g))
        yield rt.walk(g, st.pickup.node)
        st.pickup_area.join(g)
        yield ready
        st.pickup_area.leave(g, served=False)
        if rt.measured(g.t_arrival):
            st.ready_wait.add((env.now - t_paid) / 60.0, g.size)
        rt.served(g)
        if g.takeaway:
            yield rt.walk(g, rt.departure_from(g.node))
            rt.leave(g)
            return
        table = st.seats.best_fit(g.size, g.node)
        if table is not None:
            st.seats.occupy(table, g.size)
        elif st.p.wait_for_table_min > 0:
            st.pickup_area.join(g)
            table = yield from st.seats.wait_for(g, st.p.wait_for_table_min * 60.0)
            st.pickup_area.leave(g, served=False)
        if table is None:
            yield rt.walk(g, rt.departure_from(g.node))
            rt.lose(g, "no_seat")
            return
        yield from self._sit(rt, st, g, table)

    def _sit(self, rt: SimRuntime, st: _State, g: CafeGroup, table: int) -> Generator:
        env = rt.env
        yield rt.walk(g, st.seats.node(table))
        st.seated.add(env.now, g.size)
        yield env.timeout(g.dwell_s)
        st.seated.add(env.now, -g.size)
        st.seats.release(table, g.size)
        yield rt.walk(g, rt.departure_from(g.node))
        rt.leave(g)

    def _prepare(self, rt: SimRuntime, st: _State, g: CafeGroup) -> Generator:
        req = st.prep.request()
        yield req
        since = st.prep.start()
        yield rt.env.timeout(g.prep_s)
        st.prep.release(req, since)

    def _table_group(self, rt: SimRuntime, st: _State, g: CafeGroup) -> Generator:
        if g.takeaway:
            yield from self._counter_group(rt, st, g)
            return
        env = rt.env
        g.node = g.entrance
        rt.arrive(g)
        t0 = env.now
        table = st.seats.best_fit(g.size, g.node)
        if table is not None:
            st.seats.occupy(table, g.size)
        elif st.p.wait_for_table_min > 0:
            st.door_q.join(g)
            table = yield from st.seats.wait_for(g, st.p.wait_for_table_min * 60.0)
            st.door_q.leave(g, served=False)
        if table is None:
            rt.lose(g, "no_seat")
            return
        node = st.seats.node(table)
        yield rt.walk(g, node)
        st.seated.add(env.now, g.size)
        t_seated = env.now
        t_waiter = yield from self._waiter_visit(rt, st, node, g.table_order_s)
        rt.record_wait(g, t_waiter - t0)  # door + waiting for a waiter to come and take the order
        t_ordered = t_waiter + g.table_order_s
        yield env.process(self._prepare(rt, st, g))  # the waiter takes the order to the kitchen first
        yield from self._waiter_visit(rt, st, node, st.p.deliver_s)
        if rt.measured(g.t_arrival):
            st.ready_wait.add((env.now - t_ordered) / 60.0, g.size)
        if rt.measured(t_seated):
            st.table_orders += 1
        rt.served(g)
        yield env.timeout(g.dwell_s)
        st.seated.add(env.now, -g.size)
        st.seats.release(table, g.size)
        yield rt.walk(g, rt.departure_from(g.node))
        rt.leave(g)

    def _waiter_visit(self, rt: SimRuntime, st: _State, node: int, work_s: float) -> Generator[Any, Any, float]:
        env = rt.env
        assert st.waiters is not None
        req = st.waiters.request()
        yield req
        since = st.waiters.start()
        waiter = Agent(id=rt.next_id(), t_arrival=env.now, size=1, speed=st.staff_speed, node=st.base)
        yield rt.walk(waiter, node)
        t_at = env.now
        yield env.timeout(work_s)
        yield rt.walk(waiter, st.base)
        st.waiters.release(req, since)
        if rt.measured(since):
            st.staff_walk_m += waiter.walk_m
        return t_at

    # -- results ------------------------------------------------------------------------------------------------
    def kpi_specs(self, cfg: ScenarioConfig) -> dict[str, KpiSpec]:
        p = self.params(cfg)
        specs = customer_kpis("Customers who got their order, per hour")
        specs["avg_wait_min"] = KpiSpec("Average wait to order", "min", False,
                                        "Average time from joining the order queue (table service: from arriving) "
                                        "until the order is taken, per person.")
        specs.update(lost_kpis(self.lost_reasons))
        specs["order_ready_wait_min"] = KpiSpec("Wait for the order", "min", False,
                                                "Average time from paying (or ordering at the table) until the "
                                                "order is handed over.")
        specs.update(utilization_kpi("cashier", "Share of staffed till time spent serving customers."))
        specs.update(utilization_kpi("barista", "Share of preparation capacity in use."))
        specs["avg_seated"] = KpiSpec("Average people seated", "people", None, "People seated, time average.")
        specs["peak_seated"] = KpiSpec("Most people seated", "people", None, "Most people seated at once.")
        specs["seat_utilization_pct"] = KpiSpec("Seat utilisation", "%", None,
                                                "Average people seated as a share of all seats.")
        if p.service_mode == "table":
            specs.update(utilization_kpi("waiter", "Share of waiter time spent walking, taking or serving orders."))
            specs["staff_walk_m_per_h"] = KpiSpec("Waiter walking", "m/h", False,
                                                  "Metres walked by all waiters per hour.")
            specs["staff_walk_m_per_order"] = KpiSpec("Waiter walking per table order", "m", False,
                                                      "Waiter metres per dine-in order (taking + serving).")
        specs.update(CROWD_KPIS)
        return specs

    def collect(self, rt: SimRuntime, st: _State) -> dict[str, float | None]:
        out = common_customer_values(rt, st.queue, self.lost_reasons)
        end = rt.end_s
        out["order_ready_wait_min"] = _r(st.ready_wait.mean())
        out["utilization_cashier"] = st.cashiers.utilization_pct()
        out["utilization_barista"] = st.prep.utilization_pct()
        out["avg_seated"] = _r(st.seated.mean(end))
        out["peak_seated"] = float(st.seated.max)
        out["seat_utilization_pct"] = _r(100.0 * st.seated.mean(end) / st.seats.total) if st.seats.total else None
        if st.waiters is not None:
            out["utilization_waiter"] = st.waiters.utilization_pct()
            out["staff_walk_m_per_h"] = _r(st.staff_walk_m / rt.measured_hours)
            out["staff_walk_m_per_order"] = _r(st.staff_walk_m / st.table_orders) if st.table_orders else None
        return out

    def series(self, rt: SimRuntime, st: _State) -> dict[str, list[float]]:
        out = super().series(rt, st)
        out["seated"] = st.seated.minute_means(rt.end_s)
        return out

    def series_specs(self, cfg: ScenarioConfig) -> dict[str, tuple[str, str]]:
        out = super().series_specs(cfg)
        out["queue_length"] = ("People queuing to order", "people")
        out["seated"] = ("People seated", "people")
        return out

    def assumptions(self, cfg: ScenarioConfig) -> list[str]:
        p = self.params(cfg)
        s = cfg.service
        st = cfg.staffing
        groups = ", ".join(f"{k} ({v * 100:.0f} %)" for k, v in cfg.demand.group_size.items())
        lines = [
            f"Demand: {cfg.demand.describe()}; group sizes {groups}.",
            f"Staff: {_staff(st, 'cashier', cfg)} cashier(s), {_staff(st, 'barista', cfg)} barista(s)"
            + (f", {_staff(st, 'waiter', cfg)} waiter(s)" if p.service_mode == "table" else "") + ".",
        ]
        if p.service_mode == "counter":
            lines += [
                f"Everyone queues once to order and pay ({s['order'].describe()} per group, "
                f"+{p.extra_person_order_s:g} s per extra person).",
                f"A group does not join when more than {p.balk_queue_length} people are already queuing "
                f"(lost: balked) and leaves the queue after waiting {s['patience'].describe()} (lost: reneged).",
            ]
        else:
            lines += [
                "Dine-in groups are seated first; a waiter walks from the kitchen pass to take the order "
                f"({s['table_order'].describe()}) and brings it when ready ({p.deliver_s:g} s at the table).",
                "Takeaway customers order at the counter like in counter service.",
            ]
        lines += [
            f"Each barista prepares up to {p.orders_per_barista} orders at once; an order takes "
            f"{s['prep'].describe()} (+{p.extra_person_prep_s:g} s per extra person).",
            f"{p.takeaway_share * 100:.0f} % of groups take away; dine-in groups take the smallest free table that "
            f"fits (tables with {p.share_min_table_seats}+ seats and bar seating can be shared) and stay "
            f"{s['dwell'].describe()}.",
            ("Dine-in groups that find no table leave at once (lost: no seat)." if p.wait_for_table_min <= 0 else
             f"Dine-in groups that find no table wait up to {p.wait_for_table_min:g} min, then leave (lost: no "
             f"seat)."),
            WALKING_NOTE.format(speed=cfg.walking_speed.describe()),
            CROWD_NOTE,
        ]
        if cfg.warmup_min > 0:
            lines.append(f"The first {cfg.warmup_min:g} minutes are warm-up and not counted in the KPIs.")
        return lines

    def result_warnings(self, result: SimulationResult) -> list[str]:
        out = super().result_warnings(result)
        k = result.kpis.get("lost_no_seat")
        lost = result.kpis.get("lost_total")
        if k and k.median and lost and lost.median and k.median >= 0.5 * lost.median and k.median >= 3:
            out.append(f"Seats are the bottleneck: about {k.median:.0f} people (median) found no free table. More "
                       "or better-sized tables, or shorter stays, would keep them.")
        return out

    def tuning_hints(self, result: SimulationResult, observed_field: str, sim: float, obs: float) -> list[str]:
        cfg = result.config
        hints: list[str] = []
        if observed_field == "avg_dwell_min":
            dwell = cfg.service["dwell"]
            p = self.params(cfg)
            dine_in = max(1.0 - p.takeaway_share, 0.05)
            new_mean = max(1.0, dwell.mean_value() + (obs - sim) / dine_in)
            hints.append(f"Set the seated dwell mean to about {new_mean:.0f} min (now {dwell.mean_value():.0f} min): "
                         f"only dine-in guests ({dine_in * 100:.0f} %) stay seated, so the venue average moves "
                         f"by {dine_in:.2f} × the change.")
        return hints


WALKING_NOTE = ("Walking follows the shortest walkable path on the plan (0.25 m body radius) at each person's own "
                "speed ({speed}), slowed in crowds by Weidmann's speed–density relation.")
CROWD_NOTE = ("Congestion: people walking (sampled every 2 s) and standing are counted on a 0.5 m grid; 1-minute "
              "average densities over 1.5 × 1.5 m are rated with Fruin's level of service (D or worse = "
              "congested). Seated people are not counted.")


def _staff(st: Staffing, role: str, cfg: ScenarioConfig) -> str:
    if st.has_shifts(role):
        return " / ".join(f"{n} ({a:g}–{b:g} min)" for a, b, n in st.schedule(role, cfg.duration_min))
    return str(st.counts.get(role, 0))


def _r(v: float | None, nd: int = 3) -> float | None:
    return None if v is None else round(float(v), nd)
