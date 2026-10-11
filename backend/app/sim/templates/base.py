"""The template contract and helpers shared by the scenario templates.

A template turns *layout + demand + staffing + service times* into a SimPy model for one kind of space. Each one
documents its assumptions in plain language (:meth:`Template.assumptions`), validates the layout with clear messages
and declares its KPIs with units and whether higher is better.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, ClassVar

from pydantic import BaseModel, ValidationError

from ...library.catalog import category_props
from ...schemas.layout import Layout
from ..geometry import KP_ROLE, GeometryOptions, SeatGroup, SimGeometry, object_role
from ..runtime import Agent, LevelTracker, SimRuntime
from ..schemas import ScenarioConfig, ScenarioValidationError, SimulationResult, Staffing


@dataclass(frozen=True)
class KpiSpec:
    label: str
    unit: str
    higher_is_better: bool | None
    description: str


CROWD_KPIS: dict[str, KpiSpec] = {
    "peak_density_p_m2": KpiSpec(
        "Peak walkway density", "p/m²", False,
        "Highest 1-minute average density where most people are walking (1.5 × 1.5 m window). Fruin walkway "
        "level of service D starts at 0.72 p/m², E at 1.08 p/m²."),
    "peak_standing_density_p_m2": KpiSpec(
        "Peak standing-crowd density", "p/m²", False,
        "Highest 1-minute average density where most people stand (queues, waiting areas, standing guests). "
        "Fruin queuing level of service D starts at 1.54 p/m², E at 3.57 p/m²."),
    "door_peak_density_p_m2": KpiSpec(
        "Peak density at doors", "p/m²", False,
        "Highest 1-minute average density within 1.5 m of an entrance or exit."),
}


def customer_kpis(served_label: str = "People served per hour") -> dict[str, KpiSpec]:
    """KPIs every customer-facing template reports (DT-FR-62)."""
    return {
        "throughput_per_h": KpiSpec("Throughput", "people/h", True, served_label + " (after the warm-up)."),
        "served": KpiSpec("People served", "people", True, "People whose service was completed."),
        "arrivals": KpiSpec("Arrivals", "people", None, "People who arrived (after the warm-up)."),
        "avg_wait_min": KpiSpec("Average wait", "min", False,
                                "Average time from joining the queue to being served, per person."),
        "p90_wait_min": KpiSpec("Wait, 90th percentile", "min", False, "9 in 10 people waited less than this."),
        "max_wait_min": KpiSpec("Longest wait", "min", False, "Longest wait of anyone served."),
        "avg_queue_len": KpiSpec("Average queue length", "people", False, "People waiting in line, time average."),
        "max_queue_len": KpiSpec("Longest queue", "people", False, "Most people waiting in line at once."),
        "lost_total": KpiSpec("People lost", "people", False, "People who left without the service they came for."),
        "lost_pct": KpiSpec("People lost", "%", False, "Lost people as a share of arrivals."),
        "avg_dwell_min": KpiSpec("Average time in venue", "min", None,
                                 "Average time from arrival to leaving, for people who completed their visit."),
        "walk_m_per_customer": KpiSpec("Walking distance per person", "m", False,
                                       "Average metres walked inside per person."),
        "peak_occupancy": KpiSpec("Peak occupancy", "people", None, "Most people inside at once."),
        "avg_occupancy": KpiSpec("Average occupancy", "people", None, "People inside, time average."),
    }


def lost_kpis(reasons: dict[str, str]) -> dict[str, KpiSpec]:
    return {f"lost_{k}": KpiSpec(f"Lost: {k.replace('_', ' ')}", "people", False, v) for k, v in reasons.items()}


def utilization_kpi(role: str, text: str) -> dict[str, KpiSpec]:
    return {f"utilization_{role}": KpiSpec(f"Utilisation: {role}", "%", None, text)}


def _round(v: float | None, nd: int = 3) -> float | None:
    return None if v is None else round(float(v), nd)


def common_customer_values(rt: SimRuntime, queue: LevelTracker, reasons: dict[str, str]) -> dict[str, float | None]:
    end = rt.end_s
    lost_total = sum(rt.lost.values())
    arrived = rt.arrived_people
    out: dict[str, float | None] = {
        "throughput_per_h": _round(rt.served_people / rt.measured_hours),
        "served": float(rt.served_people),
        "arrivals": float(arrived),
        "avg_wait_min": _round(rt.waits.mean()),
        "p90_wait_min": _round(rt.waits.quantile(0.9)),
        "max_wait_min": _round(rt.waits.max()),
        "avg_queue_len": _round(queue.mean(end)),
        "max_queue_len": float(queue.max),
        "lost_total": float(lost_total),
        "lost_pct": _round(100.0 * lost_total / arrived if arrived else 0.0),
        "avg_dwell_min": _round(rt.dwell.mean()),
        "walk_m_per_customer": _round(rt.walked.mean()),
        "peak_occupancy": float(rt.occupancy.max),
        "avg_occupancy": _round(rt.occupancy.mean(end)),
    }
    for k in reasons:
        out[f"lost_{k}"] = float(rt.lost.get(k, 0))
    return out


class SeatManager:
    """Free seats per seat group (tables, sofas, bar rows).

    * :meth:`best_fit` (cafés): the smallest *empty* group that fits, nearest first; if none, a partly used group
      that may be shared (``share_min_seats`` or more seats, or bar seating) with enough free seats.
    * :meth:`nearest` (events): the nearest group with enough free seats (tables are shared).
    * :meth:`random_fit` (assigned seating): a random group with enough free seats, weighted by free seats.
    Groups never split over several tables.
    """

    def __init__(self, rt: SimRuntime, groups: list[SeatGroup], share_min_seats: int | None):
        self.rt = rt
        self.groups = groups
        self.free = [g.capacity for g in groups]
        self.parties = [0] * len(groups)
        self.share_min = share_min_seats
        self.total = sum(g.capacity for g in groups)
        self.largest = max((g.capacity for g in groups), default=0)
        self.waitlist: list[list[Any]] = []

    def node(self, i: int) -> int:
        return self.groups[i].node

    def can_share(self, i: int) -> bool:
        g = self.groups[i]
        return self.share_min is None or g.kind == "bar" or g.capacity >= self.share_min

    def best_fit(self, size: int, from_node: int) -> int | None:
        row = self.rt.dist[from_node]
        best, key_best = None, None
        for i, g in enumerate(self.groups):
            if self.parties[i] == 0 and g.capacity >= size:
                key = (g.capacity, row[g.node], i)
                if key_best is None or key < key_best:
                    best, key_best = i, key
        if best is not None:
            return best
        for i, g in enumerate(self.groups):
            if self.parties[i] > 0 and self.free[i] >= size and self.can_share(i):
                key = (0, row[g.node], i)
                if key_best is None or key < key_best:
                    best, key_best = i, key
        return best

    def nearest(self, size: int, from_node: int) -> int | None:
        row = self.rt.dist[from_node]
        best, best_d = None, None
        for i, g in enumerate(self.groups):
            if self.free[i] >= size and (best_d is None or row[g.node] < best_d):
                best, best_d = i, row[g.node]
        return best

    def random_fit(self, size: int, u: float) -> int | None:
        weights = [self.free[i] if self.free[i] >= size else 0 for i in range(len(self.groups))]
        total = sum(weights)
        if total <= 0:
            return None
        target, acc = u * total, 0.0
        for i, w in enumerate(weights):
            acc += w
            if w and acc >= target:
                return i
        return max(i for i, w in enumerate(weights) if w)

    def occupy(self, i: int, size: int) -> None:
        self.free[i] -= size
        self.parties[i] += 1

    def release(self, i: int, size: int) -> None:
        self.free[i] += size
        self.parties[i] -= 1
        self._serve_waitlist()

    def wait_for(self, agent: Agent, max_wait_s: float) -> Generator[Any, Any, int | None]:
        """Wait (FIFO, first that fits) up to ``max_wait_s`` for a group of seats; returns it already occupied."""
        env = self.rt.env
        ev = env.event()
        entry = [agent, ev]
        self.waitlist.append(entry)
        yield ev | env.timeout(max_wait_s)
        if ev.triggered:
            return ev.value
        self.waitlist.remove(entry)
        return None

    def _serve_waitlist(self) -> None:
        for entry in list(self.waitlist):
            agent, ev = entry
            i = self.best_fit(agent.size, agent.node)
            if i is not None:
                self.occupy(i, agent.size)
                self.waitlist.remove(entry)
                ev.succeed(i)


class Template(ABC):
    """A scenario template (DT-FR-60). Subclasses set the class attributes and implement the abstract methods."""

    id: ClassVar[str]
    name: ClassVar[str]
    description: ClassVar[str]
    space_types: ClassVar[tuple[str, ...]]
    Params: ClassVar[type[BaseModel]]
    service_keys: ClassVar[dict[str, str]]
    staff_roles: ClassVar[dict[str, str]]
    lost_reasons: ClassVar[dict[str, str]] = {}
    primary_role: ClassVar[str | None] = None      # staff role whose service drives the main queue
    primary_service: ClassVar[str | None] = None   # service key of that service
    # observed metric -> KPI used for calibration (DT-FR-63)
    calibration_map: ClassVar[dict[str, str]] = {
        "avg_queue_length": "avg_queue_len", "avg_wait_min": "avg_wait_min", "avg_dwell_min": "avg_dwell_min",
        "throughput_per_h": "throughput_per_h", "peak_occupancy": "peak_occupancy",
    }

    # -- configuration --------------------------------------------------------------------------------------------
    @abstractmethod
    def default_config(self) -> ScenarioConfig:
        """A complete, documented scenario with sensible defaults."""

    def params(self, cfg: ScenarioConfig) -> Any:
        return self.Params.model_validate(cfg.params)

    def resolve_config(self, cfg: ScenarioConfig) -> tuple[ScenarioConfig, list[str]]:
        """Fill service times, parameters and staff left out with the defaults; reject unknown keys."""
        if cfg.template != self.id:
            raise ScenarioValidationError([f"Scenario is for template '{cfg.template}', not '{self.id}'."])
        d = self.default_config()
        problems: list[str] = []
        notes: list[str] = []
        unknown = [k for k in cfg.service if k not in self.service_keys]
        if unknown:
            problems.append(f"Unknown service time(s) {', '.join(unknown)} for {self.name}; "
                            f"expected {', '.join(self.service_keys)}.")
        service = {**d.service, **{k: v for k, v in cfg.service.items() if k in self.service_keys}}
        params: dict[str, Any] = dict(d.params)
        try:
            params = self.Params.model_validate({**d.params, **cfg.params}).model_dump()
        except ValidationError as exc:
            for err in exc.errors():
                loc = ".".join(str(p) for p in err["loc"])
                problems.append(f"params.{loc}: {err['msg']}")
        extra_roles = [r for r in cfg.staffing.roles() if r not in self.staff_roles]
        if extra_roles:
            notes.append(f"Staff role(s) {', '.join(extra_roles)} are not used by {self.name} "
                         f"(it uses {', '.join(self.staff_roles)}).")
        if problems:
            raise ScenarioValidationError(problems)
        staffing = Staffing(counts={**d.staffing.counts, **cfg.staffing.counts}, shifts=cfg.staffing.shifts)
        resolved = cfg.model_copy(update={"service": service, "params": params, "staffing": staffing})
        return resolved, notes

    def validate_config(self, cfg: ScenarioConfig) -> list[str]:
        """Problems that make the (resolved) scenario impossible to simulate."""
        return []

    def validate_geometry(self, geom: SimGeometry) -> list[str]:
        """Problems found once the walking network is built (e.g. nothing reachable to serve customers)."""
        return []

    @abstractmethod
    def validate_layout(self, layout: Layout, config: ScenarioConfig | None = None) -> list[str]:
        """Human-readable reasons the layout cannot be simulated with this template (empty = fine)."""

    @abstractmethod
    def geometry_options(self, cfg: ScenarioConfig) -> GeometryOptions:
        ...

    # -- model ------------------------------------------------------------------------------------------------------
    @abstractmethod
    def setup(self, rt: SimRuntime) -> Any:
        """Create the SimPy processes; returns the state :meth:`collect` reads."""

    @abstractmethod
    def collect(self, rt: SimRuntime, state: Any) -> dict[str, float | None]:
        """KPI values of one run (crowd KPIs are added by the engine)."""

    def series(self, rt: SimRuntime, state: Any) -> dict[str, list[float]]:
        end = rt.end_s
        return {"queue_length": rt.level("queue").minute_means(end),
                "occupancy": rt.occupancy.minute_means(end)}

    @abstractmethod
    def kpi_specs(self, cfg: ScenarioConfig) -> dict[str, KpiSpec]:
        ...

    def series_specs(self, cfg: ScenarioConfig) -> dict[str, tuple[str, str]]:
        return {"queue_length": ("People in queue", "people"), "occupancy": ("People inside", "people"),
                "crowd_density": ("Highest walkway density", "p/m²")}

    # -- explanation ----------------------------------------------------------------------------------------------
    @abstractmethod
    def assumptions(self, cfg: ScenarioConfig) -> list[str]:
        """The model in plain language, with this scenario's numbers."""

    def result_warnings(self, result: SimulationResult) -> list[str]:
        """Plain-language warnings derived from the aggregated KPIs (bottlenecks, overload)."""
        out = []
        for key, kpi in result.kpis.items():
            if key.startswith("utilization_") and kpi.median is not None and kpi.median >= 90:
                out.append(f"{kpi.label} is {kpi.median:.0f} % (median): this resource is the bottleneck and "
                           f"queues will keep growing at busy times.")
        lost = result.kpis.get("lost_pct")
        if lost is not None and lost.median is not None and lost.median >= 10:
            out.append(f"{lost.median:.0f} % of people are lost (median over seeds).")
        return out

    def tuning_hints(self, result: SimulationResult, observed_field: str, sim: float, obs: float) -> list[str]:
        """Concrete calibration suggestions when a simulated value misses the observed one (DT-FR-63)."""
        return []

    def evacuation_occupants(self, result: SimulationResult) -> int:
        k = result.kpis.get("peak_occupancy")
        return int(round(k.median)) if k is not None and k.median is not None else 0

    def describe(self) -> dict[str, Any]:
        """Catalogue entry for the API: what the template needs and its defaults."""
        cfg = self.default_config()
        return {
            "id": self.id, "name": self.name, "description": self.description,
            "space_types": list(self.space_types),
            "service": {k: {"description": v, "default": cfg.service[k].model_dump(mode="json")}
                        for k, v in self.service_keys.items()},
            "staff_roles": self.staff_roles,
            "params": {k: {"description": f.description, "default": cfg.params.get(k)}
                       for k, f in self.Params.model_fields.items()},
            "lost_reasons": self.lost_reasons,
            "kpis": {k: vars(v) for k, v in self.kpi_specs(cfg).items()},
            "default_config": cfg.model_dump(mode="json"),
            "assumptions": self.assumptions(cfg),
        }


# -- layout helpers ---------------------------------------------------------------------------------------------
def has_entrance(layout: Layout) -> bool:
    if any(k.kind == "entrance" for k in layout.key_points):
        return True
    return any(op.kind in ("door", "opening") for op in layout.openings)


def roles_present(layout: Layout) -> list[str]:
    """Service roles available in the layout: objects first, then key points that can stand in for them."""
    roles = [object_role(o) for o in layout.objects]
    roles += [KP_ROLE[k.kind] for k in layout.key_points if k.kind in KP_ROLE]
    return [r for r in dict.fromkeys(roles) if r]


def seat_count(layout: Layout) -> int:
    return sum(o.seats for o in layout.objects if category_props(o.category).seating or o.seats > 0)


ENTRANCE_MESSAGE = ("No entrance found: mark a door as an entrance (or any door/opening) or add an Entrance "
                    "key point.")

