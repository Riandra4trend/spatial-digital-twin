"""Scenario, demand and result models for the what-if simulator (DT-FR-60..64).

A scenario is *option (layout) + demand profile + staffing + service times*, interpreted by a template per space
type (see :mod:`app.sim.templates`). Every model is plain pydantic, so scenarios and results round-trip through JSON
(``model_dump(mode="json")``) for the API, the job queue and the database.

Units: minutes for clock-like quantities (``*_min``), metres, people. Random quantities carry their own unit
(:attr:`Distribution.unit`), so "dwell: lognormal, mean 35 min" reads exactly as a café owner would say it.
"""
from __future__ import annotations

import math
import re
from typing import Annotated, Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ENGINE_VERSION = "sim-1.0.0"

Finite = Annotated[float, Field(allow_inf_nan=False)]
NonNeg = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Minute = Annotated[float, Field(ge=0, le=7 * 24 * 60, allow_inf_nan=False)]

_CLOCK = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class ScenarioValidationError(ValueError):
    """The layout or the scenario cannot be simulated; ``problems`` are human-readable reasons."""

    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems) or "invalid scenario")


class _In(BaseModel):
    """Input models reject unknown fields so a typo never silently falls back to a default."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class _Out(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


def clock_label(start_time: str, minute: float) -> str:
    """``"07:00"`` + 75 min → ``"08:15"`` (wraps at midnight)."""
    m = _CLOCK.match(start_time)
    base = int(m.group(1)) * 60 + int(m.group(2)) if m else 0
    total = int(round(base + minute)) % (24 * 60)
    return f"{total // 60:02d}:{total % 60:02d}"


# --------------------------------------------------------------------------------------------------------------
# Distributions
# --------------------------------------------------------------------------------------------------------------
DistKind = Literal["fixed", "exponential", "normal", "lognormal", "triangular", "uniform"]
DistUnit = Literal["s", "min", "count", "m/s"]
_PARAMS: dict[str, tuple[str, ...]] = {
    "fixed": ("value",),
    "exponential": ("mean",),
    "normal": ("mean", "sd"),
    "lognormal": ("mean", "sd"),
    "triangular": ("low", "mode", "high"),
    "uniform": ("low", "high"),
}
_ALL_PARAMS = ("value", "mean", "sd", "low", "mode", "high")
_SECONDS = {"s": 1.0, "min": 60.0}


class Distribution(_In):
    """A random quantity, e.g. "ordering takes 45–90 s" = ``Distribution.uniform(45, 90)``.

    Parameters by kind (all in ``unit``):

    * ``fixed``: ``value`` (always the same)
    * ``exponential``: ``mean`` (memoryless; many short, a few long)
    * ``normal``: ``mean``, ``sd`` (symmetric bell)
    * ``lognormal``: ``mean``, ``sd`` of the quantity itself, not of its logarithm (right-skewed: most people stay
      about the mean, a few stay much longer; good for dwell times)
    * ``triangular``: ``low``, ``mode`` (most likely), ``high``
    * ``uniform``: ``low``, ``high`` (every value in between equally likely)

    Samples are clamped to ``>= 0`` (and to ``cap`` when given), so a wide normal never yields a negative duration.
    """

    kind: DistKind
    value: NonNeg | None = None
    mean: NonNeg | None = None
    sd: NonNeg | None = None
    low: NonNeg | None = None
    mode: NonNeg | None = None
    high: NonNeg | None = None
    unit: DistUnit = "s"
    cap: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None

    @model_validator(mode="after")
    def _check(self) -> "Distribution":
        need = _PARAMS[self.kind]
        missing = [p for p in need if getattr(self, p) is None]
        if missing:
            raise ValueError(f"a {self.kind} distribution needs {', '.join(need)} (missing {', '.join(missing)})")
        extra = [p for p in _ALL_PARAMS if p not in need and getattr(self, p) is not None]
        if extra:
            raise ValueError(f"a {self.kind} distribution takes {', '.join(need)}, not {', '.join(extra)}")
        if self.kind in ("exponential", "lognormal") and not self.mean > 0:  # type: ignore[operator]
            raise ValueError(f"a {self.kind} distribution needs mean > 0")
        if self.kind == "triangular" and not (self.low <= self.mode <= self.high):  # type: ignore[operator]
            raise ValueError("a triangular distribution needs low <= mode <= high")
        if self.kind == "uniform" and self.low > self.high:  # type: ignore[operator]
            raise ValueError("a uniform distribution needs low <= high")
        return self

    # -- constructors -----------------------------------------------------------------------------------------
    @classmethod
    def fixed(cls, value: float, unit: str = "s") -> "Distribution":
        return cls(kind="fixed", value=value, unit=unit)  # type: ignore[arg-type]

    @classmethod
    def exponential(cls, mean: float, unit: str = "s", cap: float | None = None) -> "Distribution":
        return cls(kind="exponential", mean=mean, unit=unit, cap=cap)  # type: ignore[arg-type]

    @classmethod
    def normal(cls, mean: float, sd: float, unit: str = "s", cap: float | None = None) -> "Distribution":
        return cls(kind="normal", mean=mean, sd=sd, unit=unit, cap=cap)  # type: ignore[arg-type]

    @classmethod
    def lognormal(cls, mean: float, sd: float, unit: str = "s", cap: float | None = None) -> "Distribution":
        return cls(kind="lognormal", mean=mean, sd=sd, unit=unit, cap=cap)  # type: ignore[arg-type]

    @classmethod
    def triangular(cls, low: float, mode: float, high: float, unit: str = "s") -> "Distribution":
        return cls(kind="triangular", low=low, mode=mode, high=high, unit=unit)  # type: ignore[arg-type]

    @classmethod
    def uniform(cls, low: float, high: float, unit: str = "s") -> "Distribution":
        return cls(kind="uniform", low=low, high=high, unit=unit)  # type: ignore[arg-type]

    # -- sampling -----------------------------------------------------------------------------------------------
    def sample(self, rng: np.random.Generator) -> float:
        """One draw in ``unit``, clamped to ``[0, cap]``.

        Every kind except ``fixed`` consumes the same number of random numbers whatever its parameters, so two
        scenarios that only differ in a parameter keep their other random draws aligned (common random numbers).
        """
        k = self.kind
        if k == "fixed":
            x = float(self.value)  # type: ignore[arg-type]
        elif k == "exponential":
            x = rng.exponential(self.mean)
        elif k == "normal":
            x = rng.normal(self.mean, self.sd)
        elif k == "lognormal":
            mean, sd = float(self.mean), float(self.sd)  # type: ignore[arg-type]
            s2 = math.log1p((sd / mean) ** 2)
            x = rng.lognormal(math.log(mean) - s2 / 2.0, math.sqrt(s2))
        elif k == "triangular":
            x = _triangular_ppf(rng.random(), float(self.low), float(self.mode), float(self.high))  # type: ignore[arg-type]
        else:
            x = rng.uniform(self.low, self.high)
        x = max(0.0, float(x))
        return min(x, self.cap) if self.cap is not None else x

    def sample_seconds(self, rng: np.random.Generator) -> float:
        return self.sample(rng) * self._seconds_factor()

    def sample_count(self, rng: np.random.Generator, minimum: int = 1) -> int:
        return max(minimum, int(round(self.sample(rng))))

    def mean_value(self) -> float:
        """Expected value in ``unit`` (ignores the effect of clamping, which is negligible for sensible inputs)."""
        k = self.kind
        if k == "fixed":
            m = float(self.value)  # type: ignore[arg-type]
        elif k in ("exponential", "normal", "lognormal"):
            m = float(self.mean)  # type: ignore[arg-type]
        elif k == "triangular":
            m = (float(self.low) + float(self.mode) + float(self.high)) / 3.0  # type: ignore[arg-type]
        else:
            m = (float(self.low) + float(self.high)) / 2.0  # type: ignore[arg-type]
        m = max(m, 0.0)
        return min(m, self.cap) if self.cap is not None else m

    def mean_seconds(self) -> float:
        return self.mean_value() * self._seconds_factor()

    def scaled(self, factor: float) -> "Distribution":
        """Same shape, every parameter multiplied by ``factor`` (used for calibration suggestions)."""
        upd = {p: getattr(self, p) * factor for p in _ALL_PARAMS if getattr(self, p) is not None}
        if self.cap is not None:
            upd["cap"] = self.cap * factor
        return self.model_copy(update=upd)

    def describe(self) -> str:
        u = {"s": " s", "min": " min", "count": "", "m/s": " m/s"}[self.unit]

        def f(v: float | None) -> str:
            return f"{v:g}" if v is not None else "?"

        k = self.kind
        if k == "fixed":
            txt = f"{f(self.value)}{u}"
        elif k == "exponential":
            txt = f"exponential, mean {f(self.mean)}{u}"
        elif k == "normal":
            txt = f"normal, mean {f(self.mean)}{u} (sd {f(self.sd)})"
        elif k == "lognormal":
            txt = f"lognormal, mean {f(self.mean)}{u} (sd {f(self.sd)})"
        elif k == "triangular":
            txt = f"{f(self.low)}–{f(self.high)}{u}, most often {f(self.mode)}"
        else:
            txt = f"{f(self.low)}–{f(self.high)}{u}"
        if self.cap is not None:
            txt += f", at most {self.cap:g}{u}"
        return txt

    def _seconds_factor(self) -> float:
        if self.unit not in _SECONDS:
            raise ValueError(f"distribution in '{self.unit}' is not a duration")
        return _SECONDS[self.unit]


def _triangular_ppf(u: float, lo: float, mode: float, hi: float) -> float:
    """Inverse CDF of the triangular distribution (one uniform draw per sample)."""
    if hi <= lo:
        return lo
    span = hi - lo
    if u < (mode - lo) / span:
        return lo + math.sqrt(u * span * (mode - lo))
    return hi - math.sqrt((1.0 - u) * span * (hi - mode))


# --------------------------------------------------------------------------------------------------------------
# Demand
# --------------------------------------------------------------------------------------------------------------
DEFAULT_GROUP_SIZES: dict[int, float] = {1: 0.4, 2: 0.35, 3: 0.15, 4: 0.1}


class RateSegment(_In):
    """``rate_per_h`` people per hour arrive between ``start_min`` and ``end_min`` (minutes after the start)."""

    start_min: Minute
    end_min: Minute
    rate_per_h: Annotated[float, Field(ge=0, le=100_000, allow_inf_nan=False)]

    @model_validator(mode="after")
    def _order(self) -> "RateSegment":
        if self.end_min <= self.start_min:
            raise ValueError("a rate segment needs end_min > start_min")
        return self


class DemandProfile(_In):
    """Who arrives and when (DT-FR-61). Demand counts **people**; people arrive in groups.

    * ``rate_table``: per time block, people per hour (e.g. 08:00–09:00 → 80/h). Groups arrive at random
      (Poisson) at ``rate / mean group size``.
    * ``window``: exactly ``total`` people between ``window_start_min`` and ``window_end_min`` (e.g. "300 guests
      arriving 18:30–19:30"), spread ``uniform``, ``normal`` (most around the middle), ``front_loaded`` or
      ``back_loaded``.
    * ``history``: replay of observed arrivals (minutes after ``start_time``), e.g. PRD 1 CCTV entry counts. Each
      entry is a person (people entering within ``group_gap_s`` of each other form a group) or, with
      ``history_unit="group"``, a group whose size is drawn from ``group_size``.
    """

    mode: Literal["rate_table", "window", "history"] = "rate_table"
    segments: list[RateSegment] = Field(default_factory=list)
    total: Annotated[int, Field(ge=0, le=1_000_000)] | None = None
    window_start_min: Minute | None = None
    window_end_min: Minute | None = None
    shape: Literal["uniform", "normal", "front_loaded", "back_loaded"] = "uniform"
    arrivals_min: list[Minute] = Field(default_factory=list)
    history_unit: Literal["person", "group"] = "person"
    group_gap_s: Annotated[float, Field(ge=0, le=60)] = 4.0
    group_size: dict[int, float] = Field(default_factory=lambda: dict(DEFAULT_GROUP_SIZES))
    start_time: str = "00:00"
    label: str | None = None

    @field_validator("group_size")
    @classmethod
    def _groups(cls, v: dict[int, float]) -> dict[int, float]:
        if not v:
            raise ValueError("group_size needs at least one size")
        for size, p in v.items():
            if not 1 <= size <= 50:
                raise ValueError("group sizes must be between 1 and 50 people")
            if not (p >= 0 and math.isfinite(p)):
                raise ValueError("group size probabilities must be >= 0")
        total = sum(v.values())
        if total <= 0:
            raise ValueError("group size probabilities must not all be zero")
        return {int(k): float(p) / total for k, p in sorted(v.items()) if p > 0}

    @field_validator("start_time")
    @classmethod
    def _clock(cls, v: str) -> str:
        if not _CLOCK.match(v):
            raise ValueError("start_time must be HH:MM (24 h)")
        return v

    @field_validator("arrivals_min")
    @classmethod
    def _sorted(cls, v: list[float]) -> list[float]:
        return sorted(v)

    @model_validator(mode="after")
    def _mode_fields(self) -> "DemandProfile":
        if self.mode == "rate_table":
            if not self.segments:
                raise ValueError("a rate_table demand needs at least one segment")
            segs = sorted(self.segments, key=lambda s: s.start_min)
            for a, b in zip(segs, segs[1:]):
                if b.start_min < a.end_min - 1e-9:
                    raise ValueError("rate_table segments must not overlap")
            self.segments = segs
        elif self.mode == "window":
            if self.total is None or self.window_start_min is None or self.window_end_min is None:
                raise ValueError("a window demand needs total, window_start_min and window_end_min")
            if self.window_end_min < self.window_start_min:
                raise ValueError("window_end_min must be >= window_start_min")
        return self

    # -- constructors ---------------------------------------------------------------------------------------------
    @classmethod
    def rate_table(cls, segments: list[tuple[float, float, float]], **kw: Any) -> "DemandProfile":
        """``segments`` = [(start_min, end_min, people_per_hour), ...]."""
        return cls(mode="rate_table", segments=[RateSegment(start_min=a, end_min=b, rate_per_h=r)
                                                for a, b, r in segments], **kw)

    @classmethod
    def window(cls, total: int, start_min: float, end_min: float, shape: str = "uniform",
               **kw: Any) -> "DemandProfile":
        return cls(mode="window", total=total, window_start_min=start_min, window_end_min=end_min,
                   shape=shape, **kw)  # type: ignore[arg-type]

    @classmethod
    def history(cls, arrivals_min: list[float], **kw: Any) -> "DemandProfile":
        return cls(mode="history", arrivals_min=arrivals_min, **kw)

    # -- helpers ---------------------------------------------------------------------------------------------------
    def mean_group_size(self) -> float:
        return sum(k * p for k, p in self.group_size.items())

    def expected_people(self, duration_min: float) -> float:
        """People expected to arrive within the first ``duration_min`` minutes."""
        if self.mode == "rate_table":
            return sum(max(0.0, min(s.end_min, duration_min) - s.start_min) * s.rate_per_h / 60.0
                       for s in self.segments)
        if self.mode == "window":
            a, b = float(self.window_start_min), float(self.window_end_min)  # type: ignore[arg-type]
            if a >= duration_min:
                return 0.0
            share = 1.0 if b <= duration_min or b <= a else (duration_min - a) / (b - a)
            return float(self.total) * share  # type: ignore[arg-type]
        n = sum(1 for t in self.arrivals_min if t < duration_min)
        return n * (self.mean_group_size() if self.history_unit == "group" else 1.0)

    def end_min(self) -> float:
        """When the last arrivals can happen."""
        if self.mode == "rate_table":
            return max(s.end_min for s in self.segments)
        if self.mode == "window":
            return float(self.window_end_min)  # type: ignore[arg-type]
        return max(self.arrivals_min, default=0.0)

    def describe(self) -> str:
        if self.mode == "rate_table":
            parts = [f"{clock_label(self.start_time, s.start_min)}–{clock_label(self.start_time, s.end_min)} "
                     f"{s.rate_per_h:g}/h" for s in self.segments]
            return "People per hour: " + ", ".join(parts)
        if self.mode == "window":
            return (f"{self.total} people arriving {clock_label(self.start_time, self.window_start_min or 0)}–"
                    f"{clock_label(self.start_time, self.window_end_min or 0)} ({self.shape.replace('_', ' ')})")
        unit = "people" if self.history_unit == "person" else "groups"
        return f"Replay of {len(self.arrivals_min)} observed arrivals ({unit})"


# --------------------------------------------------------------------------------------------------------------
# Staffing
# --------------------------------------------------------------------------------------------------------------
class Shift(_In):
    """``count`` staff of ``role`` work from ``start_min`` to ``end_min`` (minutes after the scenario start)."""

    role: str
    start_min: Minute
    end_min: Minute
    count: Annotated[int, Field(ge=0, le=1000)]

    @model_validator(mode="after")
    def _order(self) -> "Shift":
        if self.end_min <= self.start_min:
            raise ValueError("a shift needs end_min > start_min")
        return self


class Staffing(_In):
    """Staff per role. A role with shifts has, at any minute, the sum of the shifts covering that minute;
    a role without shifts has ``counts[role]`` for the whole scenario. A plain ``{"cashier": 2}`` is accepted."""

    counts: dict[str, Annotated[int, Field(ge=0, le=1000)]] = Field(default_factory=dict)
    shifts: list[Shift] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _plain(cls, data: Any) -> Any:
        if isinstance(data, dict) and data and not ({"counts", "shifts"} & set(data)):
            return {"counts": data}
        return data

    def roles(self) -> list[str]:
        out = list(self.counts)
        out += [s.role for s in self.shifts if s.role not in out]
        return list(dict.fromkeys(out))

    def has_shifts(self, role: str) -> bool:
        return any(s.role == role for s in self.shifts)

    def count_at(self, role: str, t_min: float) -> int:
        if self.has_shifts(role):
            return sum(s.count for s in self.shifts if s.role == role and s.start_min <= t_min < s.end_min)
        return int(self.counts.get(role, 0))

    def schedule(self, role: str, duration_min: float) -> list[tuple[float, float, int]]:
        """Piecewise-constant ``[(start_min, end_min, count)]`` covering ``[0, duration_min]``."""
        cuts = {0.0, float(duration_min)}
        for s in self.shifts:
            if s.role == role:
                cuts.update(t for t in (float(s.start_min), float(s.end_min)) if 0 < t < duration_min)
        pts = sorted(cuts)
        out: list[tuple[float, float, int]] = []
        for a, b in zip(pts, pts[1:]):
            n = self.count_at(role, a)
            if out and out[-1][2] == n:
                out[-1] = (out[-1][0], b, n)
            else:
                out.append((a, b, n))
        return out

    def max_count(self, role: str, duration_min: float) -> int:
        return max((n for *_, n in self.schedule(role, duration_min)), default=0)


# --------------------------------------------------------------------------------------------------------------
# Scenario
# --------------------------------------------------------------------------------------------------------------
def _default_speed() -> Distribution:
    return Distribution.normal(1.2, 0.2, unit="m/s", cap=2.0)


class ScenarioConfig(_In):
    """One what-if scenario. ``service`` and ``params`` are template specific; keys left out take the template's
    documented defaults (see ``Template.default_config()``). Seeds ``base_seed .. base_seed + seeds - 1`` are run."""

    template: str
    name: str | None = None
    level_id: str | None = None
    duration_min: Annotated[float, Field(gt=0, le=24 * 60, allow_inf_nan=False)] = 180.0
    warmup_min: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0.0
    demand: DemandProfile
    staffing: Staffing = Field(default_factory=Staffing)
    service: dict[str, Distribution] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    seeds: Annotated[int, Field(ge=1, le=200)] = 10
    base_seed: Annotated[int, Field(ge=0, le=2**31)] = 1
    walking_speed: Distribution = Field(default_factory=_default_speed)
    movement: Literal["grid", "jupedsim"] = "grid"
    max_events: Annotated[int, Field(ge=1000, le=100_000_000)] = 5_000_000

    @model_validator(mode="after")
    def _warmup(self) -> "ScenarioConfig":
        if self.warmup_min >= self.duration_min:
            raise ValueError("warmup_min must be shorter than duration_min")
        if self.walking_speed.unit != "m/s":
            raise ValueError("walking_speed must be in m/s")
        return self

    def seed_list(self) -> list[int]:
        return [self.base_seed + i for i in range(self.seeds)]


# --------------------------------------------------------------------------------------------------------------
# Observations (calibration input, DT-FR-63)
# --------------------------------------------------------------------------------------------------------------
class ObservedMetrics(_In):
    """What was measured in the real space over a comparable period (PRD 1 analytics or entered by hand).
    Leave unknown values out; queue and dwell are the calibration targets (±15 %)."""

    avg_queue_length: NonNeg | None = None      # people waiting in line, time average
    avg_wait_min: NonNeg | None = None          # minutes from joining the line to being served
    avg_dwell_min: NonNeg | None = None         # minutes from entering to leaving
    throughput_per_h: NonNeg | None = None      # people served per hour
    peak_occupancy: NonNeg | None = None        # most people inside at once
    period: str | None = None
    source: Literal["prd1", "manual"] = "prd1"
    notes: str | None = None


# --------------------------------------------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------------------------------------------
LosLevel = Literal["A", "B", "C", "D", "E", "F"]


class KpiRange(_Out):
    """A KPI over the seeds (DT-FR-64): show ``p10``–``p90`` as the likely range and ``median`` as the headline."""

    label: str
    unit: str
    higher_is_better: bool | None = None  # None: neither direction is better (e.g. utilisation, dwell)
    description: str = ""
    n: int = 0
    min: float | None = None
    p10: float | None = None
    median: float | None = None
    mean: float | None = None
    p90: float | None = None
    max: float | None = None


class SeriesBand(_Out):
    """Per-minute band over the seeds; the value of minute ``m`` is the average over ``[m, m + 1)``."""

    label: str
    unit: str
    minutes: list[int]
    clock: list[str]
    median: list[float]
    p10: list[float]
    p90: list[float]


class Hotspot(_Out):
    """A congested place: peak 1-minute density around (x, y), rated with Fruin's level of service (walkway
    table for walking crowds, queuing table for standing crowds such as queues and waiting areas)."""

    x: float
    y: float
    peak_density: float              # people per m² (1.5 m × 1.5 m window, 1-minute average)
    los: LosLevel
    kind: Literal["walkway", "standing"]
    minute: int | None = None
    clock: str | None = None
    near: str | None = None
    congested_minutes: float = 0.0   # minutes at LOS D or worse
    p10: float | None = None         # across seeds (aggregated results only)
    p90: float | None = None
    seeds_congested: int | None = None


class Heatmap(_Out):
    """Peak-density grid for the plan overlay. ``values`` is row-major; row 0 is the row at ``origin`` (lowest y)."""

    origin: tuple[float, float]
    cell: float
    cols: int
    rows: int
    values: list[float]
    max: float
    unit: str = "p/m²"
    metric: str = "peak_density"
    standing: list[int] | None = None     # 1 where the peak was a standing crowd (queuing LOS table)
    peak_minute: list[int] | None = None


class RunResult(_Out):
    """One seed of one scenario."""

    seed: int
    kpis: dict[str, float | None]
    series: dict[str, list[float]] = Field(default_factory=dict)
    hotspots: list[Hotspot] = Field(default_factory=list)
    heatmap: Heatmap | None = None
    congested_minutes: list[float] | None = None  # per heatmap cell
    events: int = 0
    truncated: bool = False
    warnings: list[str] = Field(default_factory=list)
    elapsed_s: float = 0.0


class RunSummary(_Out):
    seed: int
    kpis: dict[str, float | None]
    events: int = 0
    truncated: bool = False
    elapsed_s: float = 0.0


class SimulationResult(_Out):
    """All seeds of one scenario, aggregated into ranges (DT-FR-62/64)."""

    engine_version: str = ENGINE_VERSION
    template: str
    template_name: str
    scenario_name: str | None = None
    level_id: str
    seeds: list[int]
    duration_min: float
    warmup_min: float
    start_time: str
    kpis: dict[str, KpiRange]
    timeseries: dict[str, SeriesBand] = Field(default_factory=dict)
    hotspots: list[Hotspot] = Field(default_factory=list)
    heatmap: Heatmap | None = None
    runs: list[RunSummary] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    geometry: dict[str, Any] = Field(default_factory=dict)
    evacuation: dict[str, Any] | None = None
    config: ScenarioConfig
    workers: int = 1
    elapsed_s: float = 0.0
