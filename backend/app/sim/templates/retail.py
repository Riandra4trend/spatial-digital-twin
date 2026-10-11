"""Retail checkout (DT-FR-60).

Step by step:

1. Shoppers arrive (a group shares one basket). Each decides how many items to buy (``items``) and how many shelf
   locations to visit (``shelves``); the locations are drawn at random, weighted by their shelf faces, and visited
   in a sensible order (always the nearest unvisited one next).
2. At each location they spend the ``browse`` time plus ``pick`` time per item taken there.
3. Checkout: shoppers with at most ``self_checkout_max_items`` items use a self-checkout kiosk when its line is no
   longer (per kiosk) than the best staffed lane; everyone else goes to a staffed lane. With
   ``queue_mode="per_lane"`` each open lane has its own line and shoppers join the shortest (nearest on ties);
   with ``"single"`` one snake line feeds all open lanes. Lanes open in layout order as cashiers are on duty.
4. A shopper abandons the basket if more than ``balk_people_per_lane`` people per open lane are already waiting
   (lost: *balked*) or after waiting longer than their patience (lost: *abandoned*).
5. Paying takes ``pay`` + items × ``scan`` at a staffed lane, ``self_pay`` + items × ``self_scan`` at a kiosk.
   Then the shopper walks out.
"""
from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from ...schemas.layout import Layout
from ..geometry import GeometryOptions, SimGeometry, Station
from ..geometry import StationRequest as SR
from ..runtime import Agent, LevelTracker, QueueArea, SimRuntime, StaffPool, WeightedSamples
from ..schemas import DemandProfile, Distribution, ScenarioConfig, Staffing
from .base import (
    CROWD_KPIS, ENTRANCE_MESSAGE, KpiSpec, Template, common_customer_values, customer_kpis, has_entrance,
    lost_kpis, roles_present, utilization_kpi,
)
from .cafe import CROWD_NOTE, WALKING_NOTE, _r, _staff

MAX_BROWSE_DRAWS = 16


class RetailParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    queue_mode: Literal["per_lane", "single"] = Field(
        "per_lane", description="per_lane: a line per staffed lane, shoppers join the shortest; single: one snake "
                                "line feeding all open lanes.")
    self_checkout_max_items: int = Field(15, ge=0, le=1000, description="Baskets with at most this many items may "
                                                                        "use self-checkout.")
    balk_people_per_lane: float = Field(6.0, ge=0, le=1000, description="A shopper abandons the basket when more "
                                                                        "than this many people per open lane wait.")


@dataclass(eq=False)
class Shopper(Agent):
    items: int = 1
    shelves: int = 1
    browse_s: list[float] = field(default_factory=list)
    pick_s: float = 0.0
    scan_s: float = 0.0
    pay_s: float = 0.0
    self_scan_s: float = 0.0
    self_pay_s: float = 0.0
    patience_s: float = 0.0
    entrance: int = 0


class _Checkout:
    """A staffed lane, the snake line feeding all lanes, or the self-checkout bank."""

    def __init__(self, rt: SimRuntime, station: Station, pool: StaffPool, queue: QueueArea, kind: str,
                 index: int = 0):
        self.rt = rt
        self.station = station
        self.pool = pool
        self.queue = queue
        self.area = rt.service_area(station)
        self.kind = kind          # "lane" | "snake" | "self"
        self.index = index
        self.in_service = 0

    def servers_now(self, staffed_lanes: int) -> int:
        if self.kind == "lane":
            return 1
        if self.kind == "snake":
            return max(0, min(staffed_lanes, self.pool.capacity))
        return self.pool.capacity

    def load(self, staffed_lanes: int) -> float:
        return (self.queue.people + self.in_service) / max(1, self.servers_now(staffed_lanes))


@dataclass
class _State:
    p: RetailParams
    queue: LevelTracker
    lanes: list[_Checkout]
    snake: _Checkout | None
    kiosks: _Checkout | None
    n_lanes: int
    spots: dict[int, list[tuple[float, float]]] = field(default_factory=dict)
    lane_open_s: float = 0.0
    self_used: int = 0
    baskets: int = 0
    staffed_wait: WeightedSamples = field(default_factory=WeightedSamples)
    self_wait: WeightedSamples = field(default_factory=WeightedSamples)
    browse_min: WeightedSamples = field(default_factory=WeightedSamples)
    items: WeightedSamples = field(default_factory=WeightedSamples)


class RetailCheckoutTemplate(Template):
    id = "retail_checkout"
    name = "Retail checkout"
    description = ("Shoppers browse shelves, then pay at staffed lanes or self-checkout kiosks. Compare per-lane "
                   "and single snake queues, staffing and layouts: waits, queue lengths, abandoned baskets, "
                   "walking distance and aisle congestion.")
    space_types = ("retail",)
    Params = RetailParams
    service_keys = {
        "browse": "Time spent looking at each shelf location visited.",
        "pick": "Time to take one item from the shelf.",
        "items": "Items in a basket.",
        "shelves": "Shelf locations visited per shopper.",
        "scan": "Staffed lane: scanning time per item.",
        "pay": "Staffed lane: payment and bagging per basket.",
        "self_scan": "Self-checkout: scanning time per item.",
        "self_pay": "Self-checkout: payment and bagging per basket.",
        "patience": "Longest a shopper waits at checkout before abandoning the basket.",
    }
    staff_roles = {"cashier": "Staffs one checkout lane each (lanes open in layout order)."}
    lost_reasons = {
        "balked": "Abandoned the basket because the checkout lines were too long.",
        "abandoned": "Left the checkout line after waiting longer than their patience.",
    }
    primary_role = "cashier"
    primary_service = "pay"

    def default_config(self) -> ScenarioConfig:
        return ScenarioConfig(
            template=self.id,
            name="Weekday after-work peak",
            duration_min=180,
            demand=DemandProfile.rate_table([(0, 60, 90), (60, 120, 140), (120, 180, 90)], start_time="16:00",
                                            group_size={1: 0.7, 2: 0.25, 3: 0.05},
                                            label="16:00–19:00, peak 17:00–18:00"),
            staffing=Staffing(counts={"cashier": 2}),
            service={
                "browse": Distribution.uniform(20, 60, "s"),
                "pick": Distribution.uniform(3, 8, "s"),
                "items": Distribution.lognormal(8, 6, "count", cap=60),
                "shelves": Distribution.triangular(1, 4, 10, "count"),
                "scan": Distribution.uniform(2, 4, "s"),
                "pay": Distribution.uniform(30, 60, "s"),
                "self_scan": Distribution.uniform(4, 8, "s"),
                "self_pay": Distribution.uniform(30, 60, "s"),
                "patience": Distribution.triangular(4, 8, 15, "min"),
            },
            params=RetailParams().model_dump(),
        )

    def validate_layout(self, layout: Layout, config: ScenarioConfig | None = None) -> list[str]:
        problems = []
        roles = roles_present(layout)
        if not any(r in roles for r in ("checkout", "self_checkout", "cashier")):
            problems.append("Retail checkout needs at least one checkout: a checkout counter, a Cashier / POS "
                            "counter or a self-checkout kiosk.")
        if not any(o.category in ("shelf", "rack", "fridge", "display") for o in layout.objects):
            problems.append("Retail checkout needs shelves, racks, fridges or displays for shoppers to browse.")
        if not has_entrance(layout):
            problems.append(ENTRANCE_MESSAGE)
        return problems

    def validate_geometry(self, geom: SimGeometry) -> list[str]:
        if geom.station("lane") is None and geom.station("self") is None:
            return ["Retail checkout needs at least one checkout that shoppers can reach."]
        if not geom.locations:
            return ["Retail checkout needs shelves, racks, fridges or displays that shoppers can reach."]
        return []

    def geometry_options(self, cfg: ScenarioConfig) -> GeometryOptions:
        p = self.params(cfg)
        return GeometryOptions(
            stations=(
                SR("lane", ("checkout", "cashier"), "Checkout", queue=True, bank=p.queue_mode == "single"),
                SR("self", ("self_checkout",), "Self-checkout", queue=True, bank=True),
            ),
            approach_from="interior", queue_feed="interior", locations="browse",
        )

    # -- model ------------------------------------------------------------------------------------------------
    def setup(self, rt: SimRuntime) -> _State:
        cfg = rt.cfg
        p: RetailParams = self.params(cfg)
        geom = rt.geom
        queue = rt.level("queue")
        lanes: list[_Checkout] = []
        snake = None
        lane_stations = geom.stations_named("lane")
        n_lanes = sum(s.servers for s in lane_stations)
        if p.queue_mode == "single" and lane_stations:
            st_ = lane_stations[0]
            pool = rt.staff("cashier", max_servers=n_lanes)
            snake = _Checkout(rt, st_, pool, rt.queue_for(st_, level=queue), "snake")
        else:
            for i, st_ in enumerate(lane_stations):
                lanes.append(_Checkout(rt, st_, rt.fixed_servers(f"lane {i + 1}", 1),
                                       rt.queue_for(st_, level=queue), "lane", i))
        kiosk_station = geom.station("self")
        kiosks = None
        if kiosk_station is not None:
            kiosks = _Checkout(rt, kiosk_station, rt.fixed_servers("self-checkout", kiosk_station.servers),
                               rt.queue_for(kiosk_station, level=queue), "self")
        if n_lanes and cfg.staffing.max_count("cashier", cfg.duration_min) == 0 and kiosks is None:
            rt.warn("No cashier is on duty and there is no self-checkout: nobody can pay.")
        st = _State(p=p, queue=queue, lanes=lanes, snake=snake, kiosks=kiosks, n_lanes=n_lanes)
        for loc in geom.locations:
            st.spots.setdefault(loc.node, loc.spots or [geom.node_pos[loc.node]])
        # staffed lane-time (per-lane mode): lanes staffed = min(cashiers on duty, lanes)
        if lanes:
            lo, hi = rt.warmup_s, rt.horizon_s
            for a, b, n in cfg.staffing.schedule("cashier", cfg.duration_min):
                st.lane_open_s += min(n, n_lanes) * max(0.0, min(b * 60, hi) - max(a * 60, lo))
        svc = cfg.service
        rng = rt.rng_agents
        shoppers = []
        n_ent = len(geom.entrances)
        for a in rt.arrivals():
            s = Shopper(id=rt.next_id(), t_arrival=a.t_s, size=a.size, speed=rt.sample_speed(),
                        items=svc["items"].sample_count(rng, 1), shelves=svc["shelves"].sample_count(rng, 1),
                        browse_s=[svc["browse"].sample_seconds(rng) for _ in range(MAX_BROWSE_DRAWS)],
                        pick_s=svc["pick"].sample_seconds(rng), scan_s=svc["scan"].sample_seconds(rng),
                        pay_s=svc["pay"].sample_seconds(rng), self_scan_s=svc["self_scan"].sample_seconds(rng),
                        self_pay_s=svc["self_pay"].sample_seconds(rng),
                        patience_s=svc["patience"].sample_seconds(rng),
                        entrance=geom.entrances[min(int(rng.random() * n_ent), n_ent - 1)])
            shoppers.append(s)
        faces = np.asarray([loc.faces for loc in geom.locations], dtype=float)
        weights = faces / faces.sum()
        rt.spawn(((s.t_arrival, s) for s in shoppers), lambda s: self._shopper(rt, st, s, weights))
        return st

    def _route(self, rt: SimRuntime, st: _State, s: Shopper, weights: np.ndarray
               ) -> list[tuple[int, int, tuple[float, float]]]:
        """(location node, items taken there, where the shopper stands) in visiting order: nearest unvisited
        location next. All random choices are made here, on arrival, so they do not depend on what happens later
        in the run (the same shoppers make the same choices in every option)."""
        locs = rt.geom.locations
        k = min(s.shelves, len(locs))
        chosen = rt.rng_choice.choice(len(locs), size=k, replace=False, p=weights)
        per_loc = rt.rng_choice.multinomial(s.items, [1.0 / k] * k)
        spot_u = rt.rng_choice.random(k)
        todo: dict[int, tuple[int, float]] = {}
        for i, n, u in zip(chosen, per_loc, spot_u):
            node = int(locs[i].node)
            prev = todo.get(node)
            todo[node] = (int(n) + (prev[0] if prev else 0), float(u) if prev is None else prev[1])
        route, cur = [], s.node
        while todo:
            row = rt.dist[cur]
            nxt = min(todo, key=lambda n: (row[n], n))
            n_items, u = todo.pop(nxt)
            spots = st.spots[nxt]
            route.append((nxt, n_items, spots[min(int(u * len(spots)), len(spots) - 1)]))
            cur = nxt
        return route

    def _staffed_lanes(self, rt: SimRuntime, st: _State) -> int:
        return min(st.n_lanes, rt.cfg.staffing.count_at("cashier", rt.env.now / 60.0))

    def _choose(self, rt: SimRuntime, st: _State, s: Shopper) -> _Checkout | None:
        staffed = self._staffed_lanes(rt, st)
        options = ([c for c in st.lanes if c.index < staffed] if st.lanes else
                   ([st.snake] if st.snake is not None and staffed > 0 else []))
        row = rt.dist[s.node]
        best = min(options, key=lambda c: (c.load(staffed), row[c.station.node])) if options else None
        k = st.kiosks
        if k is not None and s.items <= st.p.self_checkout_max_items:
            if best is None or k.load(staffed) <= best.load(staffed):
                return k
        return best

    def _shopper(self, rt: SimRuntime, st: _State, s: Shopper, weights: np.ndarray) -> Generator:
        env = rt.env
        s.node = s.entrance
        rt.arrive(s)
        t_browse = env.now
        for i, (node, n_items, spot) in enumerate(self._route(rt, st, s, weights)):
            yield rt.walk(s, node)
            token = rt.stand_at(spot, s.size)
            yield env.timeout(s.browse_s[i % MAX_BROWSE_DRAWS] + n_items * s.pick_s)
            rt.unstand(token)
        if rt.measured(s.t_arrival):
            st.browse_min.add((env.now - t_browse) / 60.0, s.size)
        co = self._choose(rt, st, s)
        staffed = self._staffed_lanes(rt, st)
        if co is None or co.queue.people / max(1, co.servers_now(staffed)) > st.p.balk_people_per_lane:
            yield rt.walk(s, rt.departure_from(s.node))
            rt.lose(s, "balked")
            return
        yield rt.walk(s, co.queue.tail_node(co.station.node))
        co.queue.join(s)
        req = co.pool.request()
        yield req | env.timeout(s.patience_s)
        if not req.triggered:
            req.cancel()
            co.queue.leave(s, served=False)
            yield rt.walk(s, rt.departure_from(s.node))
            rt.lose(s, "abandoned")
            return
        waited = co.queue.leave(s)
        if rt.measured(s.t_arrival):
            (st.self_wait if co.kind == "self" else st.staffed_wait).add(waited / 60.0, s.size)
            st.items.add(s.items, 1)
            st.baskets += 1
            if co.kind == "self":
                st.self_used += 1
        s.node = co.station.node
        since = co.pool.start()
        co.in_service += s.size
        co.area.join(s)
        service = (s.self_pay_s + s.items * s.self_scan_s) if co.kind == "self" else (s.pay_s + s.items * s.scan_s)
        yield env.timeout(service)
        co.area.leave(s, served=False)
        co.in_service -= s.size
        co.pool.release(req, since)
        rt.served(s)
        yield rt.walk(s, rt.departure_from(s.node))
        rt.leave(s)

    # -- results ------------------------------------------------------------------------------------------------
    def kpi_specs(self, cfg: ScenarioConfig) -> dict[str, KpiSpec]:
        specs = customer_kpis("Shoppers (and their companions) who paid, per hour")
        specs["avg_wait_min"] = KpiSpec("Average checkout wait", "min", False,
                                        "Average time in a checkout line, per person.")
        specs["avg_queue_len"] = KpiSpec("Average checkout queue", "people", False,
                                         "People waiting in all checkout lines, time average.")
        specs["max_queue_len"] = KpiSpec("Longest checkout queue", "people", False,
                                         "Most people waiting in all checkout lines at once.")
        specs.update(lost_kpis(self.lost_reasons))
        specs["transactions_per_h"] = KpiSpec("Transactions", "baskets/h", True, "Baskets paid per hour.")
        specs["staffed_wait_min"] = KpiSpec("Wait at staffed lanes", "min", False,
                                            "Average wait in staffed lane lines.")
        specs["self_wait_min"] = KpiSpec("Wait at self-checkout", "min", False,
                                         "Average wait in the self-checkout line.")
        specs["self_checkout_share_pct"] = KpiSpec("Self-checkout share", "%", None,
                                                   "Share of baskets paid at self-checkout.")
        specs["browse_min"] = KpiSpec("Time shopping", "min", None, "Average time from entering to reaching "
                                                                    "checkout.")
        specs["avg_basket_items"] = KpiSpec("Items per basket", "items", None, "Average items per basket paid.")
        specs.update(utilization_kpi("cashier", "Share of staffed lane time spent serving shoppers."))
        specs.update(utilization_kpi("self_checkout", "Share of kiosk time in use."))
        specs.update(CROWD_KPIS)
        return specs

    def collect(self, rt: SimRuntime, st: _State) -> dict[str, float | None]:
        out = common_customer_values(rt, st.queue, self.lost_reasons)
        out["transactions_per_h"] = _r(rt.served_groups / rt.measured_hours)
        out["staffed_wait_min"] = _r(st.staffed_wait.mean())
        out["self_wait_min"] = _r(st.self_wait.mean())
        out["self_checkout_share_pct"] = _r(100.0 * st.self_used / st.baskets) if st.baskets else None
        out["browse_min"] = _r(st.browse_min.mean())
        out["avg_basket_items"] = _r(st.items.mean())
        if st.snake is not None:
            out["utilization_cashier"] = st.snake.pool.utilization_pct()
        elif st.lanes:
            busy = sum(c.pool.busy_s for c in st.lanes)
            out["utilization_cashier"] = _r(100.0 * busy / st.lane_open_s, 2) if st.lane_open_s > 0 else None
        out["utilization_self_checkout"] = st.kiosks.pool.utilization_pct() if st.kiosks is not None else None
        return out

    def series_specs(self, cfg: ScenarioConfig) -> dict[str, tuple[str, str]]:
        out = super().series_specs(cfg)
        out["queue_length"] = ("People in checkout lines", "people")
        out["occupancy"] = ("Shoppers in the store", "people")
        return out

    def assumptions(self, cfg: ScenarioConfig) -> list[str]:
        p = self.params(cfg)
        s = cfg.service
        groups = ", ".join(f"{k} ({v * 100:.0f} %)" for k, v in cfg.demand.group_size.items())
        mode = ("each open lane has its own line; shoppers join the shortest (nearest on ties)"
                if p.queue_mode == "per_lane" else "one snake line feeds all open lanes")
        return [
            f"Demand: {cfg.demand.describe()}; group sizes {groups} (a group shares one basket).",
            f"Staff: {_staff(cfg.staffing, 'cashier', cfg)} cashier(s); lanes open in layout order as cashiers are "
            f"on duty. Self-checkout kiosks need no cashier.",
            f"Each shopper buys {s['items'].describe()} items and visits {s['shelves'].describe()} shelf "
            f"locations (chosen at random, weighted by shelf faces, nearest next), spending "
            f"{s['browse'].describe()} at each plus {s['pick'].describe()} per item.",
            f"Checkout: {mode}. Baskets of up to {p.self_checkout_max_items} items go to self-checkout when its "
            f"line per kiosk is not longer than the best staffed lane.",
            f"Staffed lane: {s['pay'].describe()} + {s['scan'].describe()} per item; self-checkout: "
            f"{s['self_pay'].describe()} + {s['self_scan'].describe()} per item.",
            f"A shopper abandons the basket when more than {p.balk_people_per_lane:g} people per open lane are "
            f"waiting (lost: balked) or after waiting {s['patience'].describe()} (lost: abandoned).",
            WALKING_NOTE.format(speed=cfg.walking_speed.describe()),
            CROWD_NOTE,
        ] + ([f"The first {cfg.warmup_min:g} minutes are warm-up and not counted in the KPIs."]
             if cfg.warmup_min > 0 else [])
