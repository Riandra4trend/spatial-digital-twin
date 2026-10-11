"""Replay, aggregate heat maps, most-used routes, period comparison and observed metrics (DT-FR-52/53, 61, 63)."""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
from shapely.geometry import Point
from shapely.strtree import STRtree
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..geometry.shapes import entrances, polygon_from_coords
from ..models import TrackPoint
from ..schemas.layout import Layout

MAX_ROWS = 2_000_000


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def load_points(db: Session, space_id: str, start: datetime, end: datetime, level: str | None = None,
                limit: int = MAX_ROWS) -> list[tuple[datetime, str, float, float, str, str]]:
    if end <= start:
        raise ValueError("end must be after start")
    if end - start > timedelta(days=31):
        raise ValueError("periods are limited to 31 days")
    q = (select(TrackPoint.t, TrackPoint.track_id, TrackPoint.x, TrackPoint.y, TrackPoint.role, TrackPoint.level_id)
         .where(TrackPoint.space_id == space_id, TrackPoint.t >= _utc(start), TrackPoint.t < _utc(end))
         .order_by(TrackPoint.t).limit(limit))
    if level:
        q = q.where(TrackPoint.level_id == level)
    return [tuple(r) for r in db.execute(q)]  # type: ignore[misc]


def replay(db: Session, space_id: str, start: datetime, end: datetime, step_s: float = 1.0) -> dict[str, Any]:
    """Compact frames for client-side playback at 1×–60× (the client interpolates between frames)."""
    rows = load_points(db, space_id, start, end, limit=600_000)
    step_s = max(1.0, step_s)
    frames: dict[int, dict[str, tuple[float, float, str]]] = defaultdict(dict)
    t0 = _utc(start).timestamp()
    for t, tid, x, y, role, _ in rows:
        k = int((_utc(t).timestamp() - t0) // step_s)
        frames[k][tid] = (round(x, 2), round(y, 2), role)
    ids: dict[str, int] = {}
    out = []
    for k in sorted(frames):
        row = []
        for tid, (x, y, role) in frames[k].items():
            idx = ids.setdefault(tid, len(ids))
            row.append([idx, x, y, {"customer": 0, "employee": 1}.get(role, 2)])
        out.append({"t": t0 + k * step_s, "a": row})
    return {"start": t0, "end": _utc(end).timestamp(), "step_s": step_s, "tracks": len(ids), "frames": out,
            "truncated": len(rows) >= 600_000}


def heatmap(db: Session, space_id: str, start: datetime, end: datetime, cell: float = 0.5,
            role: str | None = None, level: str | None = None) -> dict[str, Any]:
    rows = load_points(db, space_id, start, end, level)
    if role:
        rows = [r for r in rows if r[4] == role]
    if not rows:
        return {"cell": cell, "origin": [0, 0], "cols": 0, "rows": 0, "values": [], "unit": "person-seconds",
                "samples": 0}
    xs = np.array([r[2] for r in rows])
    ys = np.array([r[3] for r in rows])
    x0, y0 = math.floor(xs.min() / cell) * cell, math.floor(ys.min() / cell) * cell
    cols = int(math.floor((xs.max() - x0) / cell)) + 1
    nrows = int(math.floor((ys.max() - y0) / cell)) + 1
    grid = np.zeros((nrows, cols))
    np.add.at(grid, (((ys - y0) // cell).astype(int), ((xs - x0) // cell).astype(int)), 1.0)
    return {"cell": cell, "origin": [x0, y0], "cols": cols, "rows": nrows, "values": grid.ravel().tolist(),
            "unit": "person-seconds", "samples": len(rows), "max": float(grid.max())}


def _tracks(rows) -> dict[str, list[tuple[float, float, float, str]]]:
    tr: dict[str, list[tuple[float, float, float, str]]] = defaultdict(list)
    for t, tid, x, y, role, _ in rows:
        tr[tid].append((_utc(t).timestamp(), x, y, role))
    return tr


def routes(db: Session, space_id: str, start: datetime, end: datetime, layout: Layout | None,
           top: int = 10) -> dict[str, Any]:
    """Most-used routes as zone sequences (e.g. Entrance → Queue → Seating) plus a coarse flow field."""
    rows = load_points(db, space_id, start, end)
    tracks = _tracks(rows)
    zones = [(z.name, polygon_from_coords(z.polygon)) for z in (layout.zones if layout else [])]
    tree = STRtree([p for _, p in zones]) if zones else None
    seqs: Counter[tuple[str, ...]] = Counter()
    durations: dict[tuple[str, ...], list[float]] = defaultdict(list)
    flow: Counter[tuple[int, int, int, int]] = Counter()
    cell = 1.0
    for pts in tracks.values():
        if len(pts) < 3:
            continue
        seq: list[str] = []
        prev_c = None
        for _, x, y, _ in pts:
            name = None
            if tree is not None:
                hits = tree.query(Point(x, y), predicate="within")
                if len(hits):
                    name = zones[int(hits[0])][0]
            if name and (not seq or seq[-1] != name):
                seq.append(name)
            c = (math.floor(x / cell), math.floor(y / cell))
            if prev_c is not None and c != prev_c:
                flow[(prev_c[0], prev_c[1], c[0], c[1])] += 1
            prev_c = c
        key = tuple(seq) or ("(no zone)",)
        seqs[key] += 1
        durations[key].append(pts[-1][0] - pts[0][0])
    total = sum(seqs.values()) or 1
    top_routes = [{"route": list(k), "tracks": n, "share": n / total,
                   "median_duration_s": float(np.median(durations[k])) if durations[k] else None}
                  for k, n in seqs.most_common(top)]
    flows = [{"from": [(a + 0.5) * cell, (b + 0.5) * cell], "to": [(c + 0.5) * cell, (d + 0.5) * cell], "count": n}
             for (a, b, c, d), n in flow.most_common(400)]
    return {"tracks": len(tracks), "routes": top_routes, "flows": flows}


def period_stats(db: Session, space_id: str, start: datetime, end: datetime, layout: Layout | None) -> dict[str, Any]:
    rows = load_points(db, space_id, start, end)
    tracks = _tracks(rows)
    per_sec: Counter[int] = Counter()
    for t, *_ in rows:
        per_sec[int(_utc(t).timestamp())] += 1
    customers = [p for p in tracks.values() if Counter(r for *_, r in p).most_common(1)[0][0] != "employee"]
    dwell = [p[-1][0] - p[0][0] for p in customers if len(p) > 1]
    queue_polys = [polygon_from_coords(z.polygon) for z in (layout.zones if layout else [])
                   if z.kind in ("queue", "checkout", "waiting")]
    q_len: list[int] = []
    waits: list[float] = []
    if queue_polys:
        by_sec: Counter[int] = Counter()
        for t, tid, x, y, role, _ in rows:
            if role != "employee" and any(q.contains(Point(x, y)) for q in queue_polys):
                by_sec[int(_utc(t).timestamp())] += 1
        q_len = [by_sec.get(s, 0) for s in per_sec]
        for p in customers:
            inside = [t for t, x, y, _ in p if any(q.contains(Point(x, y)) for q in queue_polys)]
            if inside:
                waits.append(inside[-1] - inside[0])
    hours = max((_utc(end) - _utc(start)).total_seconds() / 3600, 1e-6)
    return {
        "visitors": len(customers),
        "tracks": len(tracks),
        "arrivals_per_hour": len(customers) / hours,
        "avg_dwell_min": float(np.mean(dwell)) / 60 if dwell else None,
        "peak_occupancy": max(per_sec.values()) if per_sec else 0,
        "avg_occupancy": float(np.mean(list(per_sec.values()))) if per_sec else 0.0,
        "avg_queue_length": float(np.mean(q_len)) if q_len else None,
        "avg_wait_min": float(np.mean(waits)) / 60 if waits else None,
        "samples": len(rows),
    }


def compare_periods(db: Session, space_id: str, a: tuple[datetime, datetime], b: tuple[datetime, datetime],
                    layout: Layout | None, cell: float = 0.5) -> dict[str, Any]:
    sa, sb = period_stats(db, space_id, *a, layout), period_stats(db, space_id, *b, layout)
    delta = {}
    for k, va in sa.items():
        vb = sb.get(k)
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
            delta[k] = {"a": va, "b": vb, "diff": vb - va, "pct": ((vb - va) / va * 100) if va else None}
    return {"a": {"stats": sa, "heatmap": heatmap(db, space_id, *a, cell=cell)},
            "b": {"stats": sb, "heatmap": heatmap(db, space_id, *b, cell=cell)}, "delta": delta}


def arrival_times(db: Session, space_id: str, start: datetime, end: datetime, layout: Layout | None,
                  near_entrance_m: float = 3.0) -> list[datetime]:
    """Customer arrival timestamps for a demand profile (DT-FR-61): first sighting of each customer track,
    preferring tracks that start near an entrance."""
    rows = load_points(db, space_id, start, end)
    tracks = _tracks(rows)
    ents = [p for _, p in entrances(layout)] if layout else []
    out = []
    for pts in tracks.values():
        roles = Counter(r for *_, r in pts)
        if roles.most_common(1)[0][0] == "employee":
            continue
        t, x, y, _ = pts[0]
        if ents and min(math.dist((x, y), e) for e in ents) > near_entrance_m and len(tracks) > 20:
            continue
        out.append(datetime.fromtimestamp(t, timezone.utc))
    return sorted(out)
