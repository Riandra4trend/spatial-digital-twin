"""Arrival generation (DT-FR-61): from a demand profile to a list of arriving groups.

Demand is counted in **people**; people arrive in groups whose sizes follow ``DemandProfile.group_size``.

* ``rate_table``: within each time block, groups arrive at random (a Poisson process) at
  ``people per hour / mean group size``. 60 people/h with a mean group of 2 means a group every 2 minutes on
  average, sometimes two close together, sometimes a gap.
* ``window``: exactly ``total`` people; group sizes are drawn until the total is reached (the last group is trimmed
  so the head count is exact), then every group gets an arrival time drawn from the window's shape.
* ``history``: observed arrival times are replayed as they happened (same for every seed). Each time is a person;
  people entering less than ``group_gap_s`` apart are treated as one group (at most 8 people).

:func:`profile_from_history` turns PRD 1 CCTV entry timestamps into a ``rate_table`` profile (people per hour per
bucket) so the observed pattern can be re-simulated with fresh randomness, scaled or compared.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

from .schemas import DemandProfile

MAX_GROUP_FROM_HISTORY = 8


@dataclass(frozen=True, slots=True)
class Arrival:
    """A group arriving ``t_s`` seconds after the scenario start."""

    t_s: float
    size: int


class GroupSizeSampler:
    """Draws group sizes from the profile's probabilities (one random number per draw)."""

    def __init__(self, profile: DemandProfile):
        sizes = sorted(profile.group_size)
        self.sizes = sizes
        self.cum = np.cumsum([profile.group_size[s] for s in sizes])
        self.cum[-1] = 1.0

    def __call__(self, rng: np.random.Generator) -> int:
        i = int(np.searchsorted(self.cum, rng.random(), side="right"))
        return self.sizes[min(i, len(self.sizes) - 1)]


def generate_arrivals(profile: DemandProfile, duration_min: float, rng: np.random.Generator) -> list[Arrival]:
    """All groups arriving within ``[0, duration_min)``, sorted by time."""
    horizon = float(duration_min) * 60.0
    sample_size = GroupSizeSampler(profile)
    out: list[Arrival] = []
    if profile.mode == "rate_table":
        mean_g = profile.mean_group_size()
        for seg in profile.segments:
            a, b = seg.start_min * 60.0, min(seg.end_min * 60.0, horizon)
            if b <= a or seg.rate_per_h <= 0:
                continue
            mean_gap = 3600.0 * mean_g / seg.rate_per_h  # seconds between groups
            t = a
            while True:
                t += rng.exponential(mean_gap)
                if t >= b:
                    break
                out.append(Arrival(float(t), sample_size(rng)))
    elif profile.mode == "window":
        total = int(profile.total or 0)
        sizes: list[int] = []
        people = 0
        while people < total:
            s = min(sample_size(rng), total - people)
            sizes.append(s)
            people += s
        times = window_times(len(sizes), float(profile.window_start_min) * 60.0,  # type: ignore[arg-type]
                             float(profile.window_end_min) * 60.0, profile.shape, rng)  # type: ignore[arg-type]
        out = [Arrival(float(t), s) for t, s in zip(times, sizes) if t < horizon]
    else:
        secs = [t * 60.0 for t in profile.arrivals_min if t * 60.0 < horizon]
        if profile.history_unit == "group":
            out = [Arrival(t, sample_size(rng)) for t in secs]
        else:
            out = [Arrival(t, n) for t, n in cluster_groups(secs, profile.group_gap_s)]
    out.sort(key=lambda a: a.t_s)
    return out


def window_times(n: int, a: float, b: float, shape: str, rng: np.random.Generator) -> np.ndarray:
    """``n`` sorted arrival times in ``[a, b]`` (seconds) following the window shape."""
    if n <= 0:
        return np.zeros(0)
    if b <= a:
        return np.full(n, a)
    if shape == "front_loaded":
        t = rng.triangular(a, a, b, n)
    elif shape == "back_loaded":
        t = rng.triangular(a, b, b, n)
    elif shape == "normal":
        mid, sd = (a + b) / 2.0, (b - a) / 4.0
        t = rng.normal(mid, sd, n)
        for _ in range(20):  # redraw the few that fall outside the window (truncated normal)
            bad = (t < a) | (t > b)
            if not bad.any():
                break
            t[bad] = rng.normal(mid, sd, int(bad.sum()))
        t = np.clip(t, a, b)
    else:
        t = rng.uniform(a, b, n)
    return np.sort(t)


def cluster_groups(times_s: list[float], gap_s: float, max_group: int = MAX_GROUP_FROM_HISTORY
                   ) -> list[tuple[float, int]]:
    """People entering less than ``gap_s`` after the previous person join that person's group."""
    out: list[tuple[float, int]] = []
    last = -math.inf
    for t in sorted(times_s):
        if out and t - last <= gap_s and out[-1][1] < max_group:
            out[-1] = (out[-1][0], out[-1][1] + 1)
        else:
            out.append((t, 1))
        last = t
    return out


def _floor_to_bucket(t: datetime, bucket_min: int) -> datetime:
    minutes = t.hour * 60 + t.minute
    floored = minutes - minutes % bucket_min
    return t.replace(hour=floored // 60, minute=floored % 60, second=0, microsecond=0)


def _minute_of_day(t: datetime) -> float:
    return t.hour * 60 + t.minute + t.second / 60.0 + t.microsecond / 6e7


def profile_from_history(timestamps: list[datetime], bucket_min: int = 15, start: datetime | None = None, *,
                         group_gap_s: float | None = 4.0) -> DemandProfile:
    """Demand profile from observed person arrivals (PRD 1 CCTV entries).

    Arrivals are counted per ``bucket_min`` bucket from ``start`` (default: the first arrival rounded down to the
    bucket) and converted to people per hour. When the timestamps span several days they are folded onto the time
    of day and averaged over the days observed (e.g. four Mondays → a typical Monday). With ``group_gap_s`` set,
    group sizes are estimated from people entering within that many seconds of each other.
    """
    if bucket_min <= 0:
        raise ValueError("bucket_min must be positive")
    ts = sorted(timestamps)
    if not ts:
        raise ValueError("no arrival timestamps")
    days = sorted({t.date() for t in ts})
    if len(days) == 1:
        base = start if start is not None else _floor_to_bucket(ts[0], bucket_min)
        offsets = [(t - base).total_seconds() / 60.0 for t in ts if t >= base]
        start_dt = base
        per_day: list[list[float]] = [offsets]
    else:
        if start is not None:
            base_min = _minute_of_day(start)
        else:
            first = min(ts, key=_minute_of_day)
            base_min = _minute_of_day(_floor_to_bucket(first, bucket_min))
        by_day: dict = {}
        for t in ts:
            m = _minute_of_day(t) - base_min
            if m >= 0:
                by_day.setdefault(t.date(), []).append(m)
        per_day = [by_day[d] for d in sorted(by_day)]
        offsets = [m for day in per_day for m in day]
        start_dt = datetime(2000, 1, 1) + timedelta(minutes=base_min)
    if not offsets:
        raise ValueError("no arrivals after the start time")
    n_days = max(1, len(days))
    n_buckets = int(math.floor(max(offsets) / bucket_min)) + 1
    counts = Counter(int(m // bucket_min) for m in offsets)
    segments = [(k * bucket_min, (k + 1) * bucket_min, counts.get(k, 0) / n_days * 60.0 / bucket_min)
                for k in range(n_buckets)]

    group_size = {1: 1.0}
    if group_gap_s:
        sizes = Counter(n for day in per_day for _, n in cluster_groups([m * 60.0 for m in day], group_gap_s))
        total = sum(sizes.values())
        group_size = {k: v / total for k, v in sorted(sizes.items())}
    label = (f"History from {ts[0]:%Y-%m-%d %H:%M} ({len(ts)} arrivals"
             + (f" over {len(days)} days" if len(days) > 1 else "") + f", {bucket_min}-min buckets)")
    return DemandProfile.rate_table(segments, group_size=group_size, start_time=f"{start_dt:%H:%M}", label=label)


def history_profile(timestamps: list[datetime], start: datetime | None = None, *,
                    unit: str = "person", group_gap_s: float = 4.0) -> DemandProfile:
    """Exact replay profile (``mode="history"``) of one day's observed arrivals."""
    ts = sorted(timestamps)
    if not ts:
        raise ValueError("no arrival timestamps")
    base = start if start is not None else ts[0].replace(second=0, microsecond=0)
    offsets = [(t - base).total_seconds() / 60.0 for t in ts if t >= base]
    return DemandProfile.history(offsets, history_unit=unit, group_gap_s=group_gap_s,  # type: ignore[arg-type]
                                 start_time=f"{base:%H:%M}", label=f"Replay of {len(offsets)} arrivals")
