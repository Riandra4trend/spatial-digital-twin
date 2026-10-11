"""Live state per space and fan-out to WebSocket viewers (DT-FR-50).

Detections arrive from PRD 1 (HTTP or WebSocket ingest), are mapped to the floor through each camera's
homography, fused across cameras and broadcast ~4×/s as anonymous avatars, queue lines, occupied tables, a
decaying density heat map and pinned alerts. Fused positions are stored once per second for replay.

The hub lives in one API process; run the live endpoints on a single worker (or put a pub/sub bus in front of
several workers) — the rest of the API is stateless.
"""
from __future__ import annotations

import asyncio
import logging
import math
import statistics
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

import numpy as np
from shapely.geometry import Point
from sqlalchemy import select

from ..config import get_settings
from ..db import SessionLocal
from ..geometry.shapes import object_footprint, polygon_from_coords
from ..library.catalog import category_props
from ..models import Option, TrackPoint, Twin
from ..schemas.layout import Layout
from .fusion import Fusion, Obs

log = logging.getLogger("sdt.live")

HEAT_CELL = 0.5
HEAT_HALF_LIFE_S = 60.0


def load_live_layout(space_id: str) -> Layout | None:
    """The as-built baseline of the latest published twin (zones, tables, service points)."""
    with SessionLocal() as db:
        twin = db.scalar(select(Twin).where(Twin.space_id == space_id, Twin.status == "published")
                         .order_by(Twin.version.desc()))
        if twin is None:
            return None
        opt = db.scalar(select(Option).where(Option.twin_id == twin.id, Option.is_baseline.is_(True)))
        data = opt.layout if opt else twin.layout
        try:
            return Layout.model_validate(data)
        except ValueError:
            return None


class SpaceLive:
    def __init__(self, space_id: str) -> None:
        s = get_settings()
        self.space_id = space_id
        self.fusion = Fusion(radius=s.live_fusion_radius_m, timeout=s.live_track_timeout_s)
        self.viewers: set[asyncio.Queue] = set()
        self.alerts: deque[dict[str, Any]] = deque(maxlen=50)
        self.layout: Layout | None = None
        self.layout_at = 0.0
        self.last_ingest = 0.0
        self.latency: deque[float] = deque(maxlen=400)
        self.clock_offset: dict[str, float] = {}
        self.heat: dict[tuple[int, int], float] = {}
        self.heat_t = time.time()
        self.persisted_at = 0.0
        self.lock = threading.Lock()
        self._geom: dict[str, Any] | None = None

    # -- inputs -------------------------------------------------------------------------------------------
    def ingest(self, camera: str, t_cam: float, items: list[tuple[str | None, float, float, str, float, str]]) -> None:
        """Called from request threads (PRD 1 ingest) and camera-stream threads (``live/streams.py``)."""
        now = time.time()
        lag = now - t_cam
        with self.lock:
            off = self.clock_offset.get(camera)
            # estimate camera-clock offset so a skewed PRD 1 clock does not drop every detection
            self.clock_offset[camera] = lag if off is None else 0.9 * off + 0.1 * lag
            t = t_cam + (self.clock_offset[camera] if abs(self.clock_offset[camera]) > 5 else 0.0)
            self.latency.append(max(lag, 0.0))
            for local_id, x, y, role, conf, level in items:
                self.fusion.add(Obs(camera, local_id, t, x, y, role, conf, level))
            self.last_ingest = now

    def add_alert(self, alert: dict[str, Any]) -> None:
        self.alerts.appendleft(alert)

    # -- derived state --------------------------------------------------------------------------------------
    def _layout_geom(self) -> dict[str, Any]:
        if self.layout is None or time.time() - self.layout_at > 30 or self._geom is None:
            self.layout = load_live_layout(self.space_id)
            self.layout_at = time.time()
            g: dict[str, Any] = {"queues": [], "tables": []}
            if self.layout is not None:
                services = [o for o in self.layout.objects if category_props(o.category).service_point]
                for z in self.layout.zones:
                    if z.kind in ("queue", "checkout", "waiting"):
                        poly = polygon_from_coords(z.polygon)
                        head = None
                        if services:
                            nearest = min(services, key=lambda o: object_footprint(o).distance(poly))
                            head = nearest.position
                        g["queues"].append((z, poly, head))
                for o in self.layout.objects:
                    if category_props(o.category).seating and o.category not in ("chair", "stool"):
                        g["tables"].append((o, object_footprint(o).buffer(0.6)))
            self._geom = g
        return self._geom

    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        now = now or time.time()
        with self.lock:
            tracks = self.fusion.step(now)
            lat = sorted(self.latency)
        avatars = [{"id": t.id, "x": round(t.x, 3), "y": round(t.y, 3), "vx": round(t.vx, 2), "vy": round(t.vy, 2),
                    "role": t.role, "cameras": len(t.cameras), "level": t.level} for t in tracks]
        geom = self._layout_geom()
        queues = []
        for z, poly, head in geom["queues"]:
            members = [a for a in avatars if poly.contains(Point(a["x"], a["y"])) and a["role"] != "employee"]
            if head is not None:
                members.sort(key=lambda a: math.dist((a["x"], a["y"]), head))
            line = ([list(head)] if head is not None and members else []) + [[a["x"], a["y"]] for a in members]
            queues.append({"zone_id": z.id, "name": z.name, "length": len(members), "line": line})
        occupied = []
        for o, area in geom["tables"]:
            n = sum(1 for a in avatars if a["role"] != "employee" and area.contains(Point(a["x"], a["y"])))
            if n:
                occupied.append({"object_id": o.id, "persons": n, "seats": o.seats})
        self._update_heat(avatars, now)
        return {
            "type": "live", "space_id": self.space_id, "t": now,
            "avatars": avatars,
            "counts": {"total": len(avatars), "customers": sum(1 for a in avatars if a["role"] == "customer"),
                       "employees": sum(1 for a in avatars if a["role"] == "employee")},
            "queues": queues, "occupied": occupied, "alerts": list(self.alerts)[:20],
            "heat": self.heat_grid(),
            "latency_ms": round(statistics.median(lat) * 1000) if lat else None,
            "stale": now - self.last_ingest > 10 if self.last_ingest else True,
        }

    def _update_heat(self, avatars: list[dict[str, Any]], now: float) -> None:
        dt = now - self.heat_t
        self.heat_t = now
        decay = 0.5 ** (dt / HEAT_HALF_LIFE_S)
        self.heat = {k: v * decay for k, v in self.heat.items() if v * decay > 0.01}
        for a in avatars:
            key = (math.floor(a["x"] / HEAT_CELL), math.floor(a["y"] / HEAT_CELL))
            self.heat[key] = self.heat.get(key, 0.0) + dt

    def heat_grid(self) -> dict[str, Any] | None:
        if not self.heat:
            return None
        keys = np.array(list(self.heat.keys()))
        c0, r0 = keys[:, 0].min(), keys[:, 1].min()
        cols, rows = keys[:, 0].max() - c0 + 1, keys[:, 1].max() - r0 + 1
        grid = np.zeros((rows, cols))
        for (cx, cy), v in self.heat.items():
            grid[cy - r0, cx - c0] = v
        return {"origin": [float(c0 * HEAT_CELL), float(r0 * HEAT_CELL)], "cell": HEAT_CELL, "cols": int(cols),
                "rows": int(rows), "values": np.round(grid, 2).ravel().tolist()}

    def persist(self, snap: dict[str, Any]) -> list[TrackPoint]:
        now = snap["t"]
        if now - self.persisted_at < 1.0 or not snap["avatars"]:
            return []
        self.persisted_at = now
        ts = datetime.fromtimestamp(now, timezone.utc)
        return [TrackPoint(space_id=self.space_id, t=ts, track_id=a["id"], x=a["x"], y=a["y"], role=a["role"],
                           level_id=a["level"], cameras=a["cameras"]) for a in snap["avatars"]]


class LiveHub:
    def __init__(self) -> None:
        self.spaces: dict[str, SpaceLive] = {}
        self._task: asyncio.Task | None = None
        self._lock = threading.Lock()

    def space(self, space_id: str) -> SpaceLive:
        with self._lock:
            sp = self.spaces.get(space_id)
            if sp is None:
                sp = self.spaces[space_id] = SpaceLive(space_id)
            return sp

    def subscribe(self, space_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=8)
        self.space(space_id).viewers.add(q)
        return q

    def unsubscribe(self, space_id: str, q: asyncio.Queue) -> None:
        sp = self.spaces.get(space_id)
        if sp is not None:
            sp.viewers.discard(q)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _run(self) -> None:
        period = 1.0 / max(get_settings().live_broadcast_hz, 0.5)
        while True:
            started = time.time()
            batch: list[TrackPoint] = []
            for sp in list(self.spaces.values()):
                if not sp.viewers and time.time() - sp.last_ingest > 30:
                    continue
                try:
                    snap = await asyncio.to_thread(sp.snapshot)
                except Exception:  # pragma: no cover - keep broadcasting other spaces
                    log.exception("live snapshot failed for %s", sp.space_id)
                    continue
                batch += sp.persist(snap)
                for q in list(sp.viewers):
                    if q.full():
                        try:
                            q.get_nowait()  # drop the oldest frame for slow viewers
                        except asyncio.QueueEmpty:
                            pass
                    q.put_nowait(snap)
            if batch:
                await asyncio.to_thread(_save_points, batch)
            await asyncio.sleep(max(0.0, period - (time.time() - started)))


def _save_points(points: list[TrackPoint]) -> None:
    try:
        with SessionLocal() as db:
            db.add_all(points)
            db.commit()
    except Exception:  # pragma: no cover
        log.exception("could not store %d track points", len(points))


hub = LiveHub()
