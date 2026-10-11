"""Event arrival and seating (DT-FR-60), e.g. a wedding reception or a gala dinner.

Step by step:

1. Guests arrive in groups following the demand profile (e.g. 300 guests between 18:30 and 19:30).
2. If the layout has a registration desk, they queue to check in. Check-in takes the ``checkin`` time per group;
   the number of check-in points is the registration staff on duty, at most ``max_staff_per_desk`` per desk.
3. They walk to a table. ``seating="free"``: the nearest table (from the desk) with enough free seats for the whole
   group. ``seating="assigned"``: their table was assigned in advance (a random table with enough free seats,
   weighted by free seats); groups always stay together.
4. Guests who find no table with enough free seats stand in the standing area (dance floor or standing zone) and
   are reported as unseated. Guests stay until the end of the scenario.

KPIs: time until 50 % and ``seated_target_pct`` % of the guests who can be seated are seated, check-in queue and
wait, congestion at doors and in aisles, peak occupancy.
"""
from __future__ import annotations

import math
from collections.abc import Generator
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ...schemas.layout import Layout
from ..geometry import GeometryOptions, SimGeometry, Station
from ..geometry import StationRequest as SR
from ..runtime import Agent, LevelTracker, QueueArea, SimRuntime, StaffPool
from ..schemas import DemandProfile, Distribution, ScenarioConfig, SimulationResult, Staffing, clock_label
from .base import (
    CROWD_KPIS, ENTRANCE_MESSAGE, KpiSpec, SeatManager, Template, common_customer_values, customer_kpis,
    has_entrance, seat_count, utilization_kpi,
)
from .cafe import CROWD_NOTE, WALKING_NOTE, _r, _staff


class EventParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seating: Literal["free", "assigned"] = Field("free", description="free: nearest table with room for the "
                                                                     "group; assigned: a pre-assigned table.")
    max_staff_per_desk: int = Field(2, ge=1, le=10, description="Check-in staff that can work at one desk.")
    seated_target_pct: float = Field(90.0, gt=0, le=100, description="Report the time until this share of the "
                                                                     "guests who can be seated are seated.")


@dataclass(eq=False)
class Guest(Agent):
    checkin_s: float = 0.0
    assign_u: float = 0.0
    entrance: int = 0


@dataclass
class _State:
    p: EventParams
    queue: LevelTracker
    seated: LevelTracker
    desk: Station | None
    desk_q: QueueArea | None
    desk_area: QueueArea | None
    desks: StaffPool | None
    seats: SeatManager
    standing: QueueArea | None
    guests_total: int
    seat_times: list[tuple[float, int]] = field(default_factory=list)
    unseated: int = 0
    checked_in: int = 0


class EventArrivalTemplate(Template):
    id = "event_arrival"
    name = "Event arrival and seating"
    description = ("Guests arrive, check in at registration desks and walk to their tables. Shows how long it takes "
                   "until guests are seated, the check-in queue, congestion at doors and aisles, and peak "
                   "occupancy.")
    space_types = ("event",)
    Params = EventParams
    service_keys = {"checkin": "Time to check in one group at a registration desk."}
    staff_roles = {"registration": "Check-in staff (at most max_staff_per_desk per registration desk)."}
    lost_reasons: dict[str, str] = {}
    primary_role = "registration"
    primary_service = "checkin"
    calibration_map = {"avg_queue_length": "avg_queue_len", "avg_wait_min": "avg_wait_min",
                       "throughput_per_h": "throughput_per_h", "peak_occupancy": "peak_occupancy"}

    def default_config(self) -> ScenarioConfig:
        return ScenarioConfig(
            template=self.id,
            name="Wedding reception arrival",
            duration_min=120,
            demand=DemandProfile.window(300, 0, 60, "normal", start_time="18:30",
                                        group_size={1: 0.25, 2: 0.5, 3: 0.1, 4: 0.15},
                                        label="300 guests arriving 18:30–19:30"),
            staffing=Staffing(counts={"registration": 2}),
            service={"checkin": Distribution.uniform(20, 40, "s")},
            params=EventParams().model_dump(),
        )

    def validate_layout(self, layout: Layout, config: ScenarioConfig | None = None) -> list[str]:
        problems = []
        if seat_count(layout) <= 0:
            problems.append("Event arrival needs tables or seats for the guests.")
        if not has_entrance(layout):
            problems.append(ENTRANCE_MESSAGE)
        return problems

    def validate_geometry(self, geom: SimGeometry) -> list[str]:
        return [] if geom.seat_groups else ["Event arrival needs tables or seats that can be reached from the "
                                            "entrance."]

    def geometry_options(self, cfg: ScenarioConfig) -> GeometryOptions:
        return GeometryOptions(
            stations=(SR("registration", ("registration", "reception"), "Registration", queue=True, bank=True),),
            seats=True, standing=True,
        )

    # -- model ------------------------------------------------------------------------------------------------
    def setup(self, rt: SimRuntime) -> _State:
        cfg = rt.cfg
        p: EventParams = self.params(cfg)
        geom = rt.geom
        queue = rt.level("queue")
        desk = geom.station("registration")
        desks = desk_q = desk_area = None
        if desk is not None:
            staff = cfg.staffing.max_count("registration", cfg.duration_min)
            if staff == 0:
                rt.warn("No registration staff on duty: guests skip check-in and walk straight to the tables.")
                desk = None
            else:
                desks = rt.staff("registration", max_servers=desk.servers * p.max_staff_per_desk)
                desk_q = rt.queue_for(desk, level=queue)
                desk_area = rt.service_area(desk)
        else:
            rt.warn("No registration desk found: guests walk straight to the tables.")
        arrivals = rt.arrivals()
        guests_total = sum(a.size for a in arrivals)
        seats = SeatManager(rt, geom.seat_groups, None)
        if guests_total > seats.total:
            rt.warn(f"{guests_total} guests but only {seats.total} seats: at least {guests_total - seats.total} "
                    f"guests cannot sit down.")
        standing = rt.crowd_area(geom.standing_spots) if geom.standing_spots else None
        st = _State(p=p, queue=queue, seated=rt.level("seated"), desk=desk, desk_q=desk_q, desk_area=desk_area,
                    desks=desks,
                    seats=seats, standing=standing, guests_total=guests_total)
        rng = rt.rng_agents
        n_ent = len(geom.entrances)
        guests = []
        for a in arrivals:
            guests.append(Guest(id=rt.next_id(), t_arrival=a.t_s, size=a.size, speed=rt.sample_speed(),
                                checkin_s=cfg.service["checkin"].sample_seconds(rng), assign_u=float(rng.random()),
                                entrance=geom.entrances[min(int(rng.random() * n_ent), n_ent - 1)]))
        rt.spawn(((g.t_arrival, g) for g in guests), lambda g: self._guests(rt, st, g))
        return st

    def _guests(self, rt: SimRuntime, st: _State, g: Guest) -> Generator:
        env = rt.env
        g.node = g.entrance
        rt.arrive(g)
        if st.desk is not None and st.desk_q is not None and st.desks is not None:
            yield rt.walk(g, st.desk_q.tail_node(st.desk.node))
            st.desk_q.join(g)
            req = st.desks.request()
            yield req
            st.desk_q.leave(g)
            g.node = st.desk.node
            since = st.desks.start()
            st.desk_area.join(g)  # type: ignore[union-attr]
            yield env.timeout(g.checkin_s)
            st.desk_area.leave(g, served=False)  # type: ignore[union-attr]
            st.desks.release(req, since)
        if rt.measured(g.t_arrival):
            st.checked_in += g.size
        rt.served(g)
        if st.p.seating == "assigned":
            table = st.seats.random_fit(g.size, g.assign_u)
        else:
            table = st.seats.nearest(g.size, g.node)
        if table is None:
            st.unseated += g.size
            if rt.geom.standing_node is not None:
                yield rt.walk(g, rt.geom.standing_node)
            if st.standing is not None:
                st.standing.join(g)
            if rt.measured(g.t_arrival):
                rt.walked.add(g.walk_m, g.size)
            return
        st.seats.occupy(table, g.size)
        yield rt.walk(g, st.seats.node(table))
        st.seated.add(env.now, g.size)
        st.seat_times.append((env.now, g.size))
        if rt.measured(g.t_arrival):
            rt.walked.add(g.walk_m, g.size)

    # -- results ------------------------------------------------------------------------------------------------
    def kpi_specs(self, cfg: ScenarioConfig) -> dict[str, KpiSpec]:
        p = self.params(cfg)
        start = cfg.demand.start_time
        base = customer_kpis("Guests through check-in per hour")
        specs = {k: base[k] for k in ("throughput_per_h", "arrivals", "avg_wait_min", "p90_wait_min",
                                      "max_wait_min", "avg_queue_len", "max_queue_len", "walk_m_per_customer",
                                      "peak_occupancy")}
        specs["avg_wait_min"] = KpiSpec("Average check-in wait", "min", False,
                                        "Average time in the registration queue, per guest.")
        specs["avg_queue_len"] = KpiSpec("Average check-in queue", "people", False,
                                         "Guests in the registration queue, time average.")
        specs["max_queue_len"] = KpiSpec("Longest check-in queue", "people", False,
                                         "Most guests in the registration queue at once.")
        specs["walk_m_per_customer"] = KpiSpec("Walk to the table", "m", False,
                                               "Average metres from the entrance (via check-in) to the table.")
        specs["time_to_50pct_seated_min"] = KpiSpec(
            "Time until 50 % seated", "min", False,
            f"Minutes after {start} until half of the guests who can be seated are seated.")
        specs["time_to_target_seated_min"] = KpiSpec(
            f"Time until {p.seated_target_pct:g} % seated", "min", False,
            f"Minutes after {start} until {p.seated_target_pct:g} % of the guests who can be seated are seated.")
        specs["last_seated_min"] = KpiSpec("Last guest seated", "min", False,
                                           f"Minutes after {start} when the last guest sat down.")
        specs["seated_guests"] = KpiSpec("Guests seated", "people", True, "Guests who found a seat.")
        specs["unseated_guests"] = KpiSpec("Guests without a seat", "people", False,
                                           "Guests who found no table with room for their whole group.")
        specs.update(utilization_kpi("registration", "Share of check-in staff time spent checking guests in."))
        specs.update(CROWD_KPIS)
        return specs

    def collect(self, rt: SimRuntime, st: _State) -> dict[str, float | None]:
        out = common_customer_values(rt, st.queue, self.lost_reasons)
        out["throughput_per_h"] = _r(st.checked_in / rt.measured_hours)
        can_sit = min(st.guests_total, st.seats.total)
        times = sorted(st.seat_times)

        def time_to(pct: float) -> float | None:
            if can_sit <= 0:
                return None
            target = math.ceil(pct / 100.0 * can_sit - 1e-9)
            acc = 0
            for t, n in times:
                acc += n
                if acc >= target:
                    return round(t / 60.0, 3)
            return None

        out["time_to_50pct_seated_min"] = time_to(50.0)
        out["time_to_target_seated_min"] = time_to(st.p.seated_target_pct)
        out["last_seated_min"] = round(times[-1][0] / 60.0, 3) if times else None
        out["seated_guests"] = float(sum(n for _, n in times))
        out["unseated_guests"] = float(st.unseated)
        out["utilization_registration"] = st.desks.utilization_pct() if st.desks is not None else None
        return out

    def series(self, rt: SimRuntime, st: _State) -> dict[str, list[float]]:
        out = super().series(rt, st)
        out["seated"] = st.seated.minute_means(rt.end_s)
        return out

    def series_specs(self, cfg: ScenarioConfig) -> dict[str, tuple[str, str]]:
        out = super().series_specs(cfg)
        out["queue_length"] = ("Guests in the check-in queue", "people")
        out["occupancy"] = ("Guests inside", "people")
        out["seated"] = ("Guests seated", "people")
        return out

    def assumptions(self, cfg: ScenarioConfig) -> list[str]:
        p = self.params(cfg)
        groups = ", ".join(f"{k} ({v * 100:.0f} %)" for k, v in cfg.demand.group_size.items())
        seating = ("the nearest table with room for the whole group" if p.seating == "free" else
                   "their assigned table (assigned at random among tables with room, weighted by free seats)")
        return [
            f"Demand: {cfg.demand.describe()}; group sizes {groups}.",
            f"Check-in: {_staff(cfg.staffing, 'registration', cfg)} registration staff, at most "
            f"{p.max_staff_per_desk} per desk, {cfg.service['checkin'].describe()} per group, one shared queue.",
            f"After check-in each group walks to {seating}; groups stay together. Guests who find no table "
            f"stand in the standing area and are counted as unseated. Guests stay until the end.",
            f"'Time until X % seated' counts from {cfg.demand.start_time} and is relative to the guests who can "
            f"be seated (all guests, or all seats when there are fewer seats than guests).",
            WALKING_NOTE.format(speed=cfg.walking_speed.describe()),
            CROWD_NOTE,
        ]

    def result_warnings(self, result: SimulationResult) -> list[str]:
        out = super().result_warnings(result)
        t = result.kpis.get("time_to_target_seated_min")
        if t is not None and t.n < len(result.seeds):
            out.append(f"In {len(result.seeds) - t.n} of {len(result.seeds)} seeds the seating target was not "
                       f"reached within the scenario.")
        q = result.kpis.get("max_queue_len")
        if q is not None and q.median is not None and q.median >= 30:
            last = result.kpis.get("time_to_target_seated_min")
            when = f" (target reached at {clock_label(result.start_time, last.median)})" if last and last.median \
                else ""
            out.append(f"The check-in queue reaches about {q.median:.0f} guests{when}: add check-in staff or a "
                       f"second desk.")
        return out
