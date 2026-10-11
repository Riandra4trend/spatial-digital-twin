"""Fusing detections from overlapping cameras into one anonymous avatar per person (DT-FR-51).

Each tick: (1) take the newest detection of every camera-local track inside a short window, (2) cluster
detections from *different* cameras that are within ``radius`` metres, (3) associate clusters with existing
global tracks (Hungarian on predicted positions, camera-local track ids as a strong prior), (4) smooth with an
alpha-beta filter, spawn new tracks, and retire tracks not seen for ``timeout`` seconds.
"""
from __future__ import annotations

import itertools
import math
import uuid
from collections import Counter, deque
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linear_sum_assignment


@dataclass
class Obs:
    camera: str
    local_id: str | None
    t: float
    x: float
    y: float
    role: str
    conf: float
    level: str = "L0"


@dataclass
class Track:
    id: str
    x: float
    y: float
    vx: float = 0.0
    vy: float = 0.0
    last_t: float = 0.0
    first_t: float = 0.0
    level: str = "L0"
    roles: deque = field(default_factory=lambda: deque(maxlen=30))
    cameras: set[str] = field(default_factory=set)
    hits: int = 0

    @property
    def role(self) -> str:
        votes = Counter(r for r in self.roles if r != "unknown")
        return votes.most_common(1)[0][0] if votes else "unknown"

    def predict(self, t: float) -> tuple[float, float]:
        dt = max(0.0, min(t - self.last_t, 1.0))
        return self.x + self.vx * dt, self.y + self.vy * dt


class Fusion:
    def __init__(self, radius: float = 0.6, gate: float = 1.2, timeout: float = 3.0, window: float = 0.6,
                 alpha: float = 0.6, beta: float = 0.2) -> None:
        self.radius, self.gate, self.timeout, self.window = radius, gate, timeout, window
        self.alpha, self.beta = alpha, beta
        self.pending: dict[tuple[str, str], Obs] = {}   # (camera, local id or idx) -> newest obs
        self.tracks: dict[str, Track] = {}
        self.local_map: dict[tuple[str, str], str] = {}  # (camera, local id) -> global track id
        self._anon = itertools.count()

    def add(self, obs: Obs) -> None:
        key = (obs.camera, obs.local_id if obs.local_id is not None else f"anon{next(self._anon)}")
        prev = self.pending.get(key)
        if prev is None or obs.t >= prev.t:
            self.pending[key] = obs

    def _cluster(self, obs: list[Obs]) -> list[list[Obs]]:
        n = len(obs)
        parent = list(range(n))

        def find(i: int) -> int:
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        pairs = []
        for i in range(n):
            for j in range(i + 1, n):
                a, b = obs[i], obs[j]
                if a.camera == b.camera or a.level != b.level:
                    continue
                d = math.hypot(a.x - b.x, a.y - b.y)
                if d <= self.radius:
                    pairs.append((d, i, j))
        for _, i, j in sorted(pairs):
            ri, rj = find(i), find(j)
            if ri == rj:
                continue
            cams_i = {obs[k].camera for k in range(n) if find(k) == ri}
            cams_j = {obs[k].camera for k in range(n) if find(k) == rj}
            if cams_i & cams_j:
                continue  # one camera never sees the same person twice
            parent[rj] = ri
        groups: dict[int, list[Obs]] = {}
        for i in range(n):
            groups.setdefault(find(i), []).append(obs[i])
        return list(groups.values())

    def step(self, now: float) -> list[Track]:
        obs = [o for o in self.pending.values() if now - o.t <= self.window]
        self.pending = {k: o for k, o in self.pending.items() if now - o.t <= self.window}
        clusters = self._cluster(obs)
        meas = []
        for c in clusters:
            w = np.array([max(o.conf, 0.05) for o in c])
            x = float(np.average([o.x for o in c], weights=w))
            y = float(np.average([o.y for o in c], weights=w))
            meas.append((x, y, c))
        live = [t for t in self.tracks.values() if now - t.last_t <= self.timeout]
        assigned_m: set[int] = set()
        assigned_t: set[str] = set()
        # prior: camera-local ids already mapped to a global track
        for mi, (_, _, c) in enumerate(meas):
            votes = Counter(self.local_map.get((o.camera, o.local_id)) for o in c if o.local_id is not None)
            votes.pop(None, None)
            if votes:
                tid = votes.most_common(1)[0][0]
                tr = self.tracks.get(tid)
                if tr is not None and tid not in assigned_t:
                    px, py = tr.predict(now)
                    if math.hypot(px - meas[mi][0], py - meas[mi][1]) <= self.gate * 2:
                        self._update(tr, meas[mi], now)
                        assigned_m.add(mi)
                        assigned_t.add(tid)
        rest_m = [i for i in range(len(meas)) if i not in assigned_m]
        rest_t = [t for t in live if t.id not in assigned_t]
        if rest_m and rest_t:
            cost = np.zeros((len(rest_t), len(rest_m)))
            for a, tr in enumerate(rest_t):
                px, py = tr.predict(now)
                for b, mi in enumerate(rest_m):
                    same_level = tr.level == meas[mi][2][0].level
                    cost[a, b] = math.hypot(px - meas[mi][0], py - meas[mi][1]) if same_level else 1e6
            rows, cols = linear_sum_assignment(cost)
            for a, b in zip(rows, cols):
                if cost[a, b] <= self.gate:
                    self._update(rest_t[a], meas[rest_m[b]], now)
                    assigned_m.add(rest_m[b])
                    assigned_t.add(rest_t[a].id)
        for mi, m in enumerate(meas):
            if mi in assigned_m:
                continue
            tr = Track(id=uuid.uuid4().hex[:12], x=m[0], y=m[1], last_t=now, first_t=now, level=m[2][0].level)
            self.tracks[tr.id] = tr
            self._update(tr, m, now, new=True)
        for tid in [k for k, t in self.tracks.items() if now - t.last_t > self.timeout]:
            del self.tracks[tid]
        if len(self.local_map) > 50_000:
            alive = set(self.tracks)
            self.local_map = {k: v for k, v in self.local_map.items() if v in alive}
        return [t for t in self.tracks.values() if now - t.last_t <= self.timeout]

    def _update(self, tr: Track, m, now: float, new: bool = False) -> None:
        x, y, c = m
        if new:
            tr.x, tr.y = x, y
        else:
            dt = max(now - tr.last_t, 1e-3)
            px, py = tr.predict(now)
            rx, ry = x - px, y - py
            tr.x, tr.y = px + self.alpha * rx, py + self.alpha * ry
            tr.vx += self.beta * rx / dt
            tr.vy += self.beta * ry / dt
            speed = math.hypot(tr.vx, tr.vy)
            if speed > 3.0:  # people do not run through cafés; damp tracking glitches
                tr.vx, tr.vy = tr.vx * 3.0 / speed, tr.vy * 3.0 / speed
        tr.last_t = now
        tr.hits += 1
        tr.cameras = {o.camera for o in c}
        for o in c:
            tr.roles.append(o.role)
            if o.local_id is not None:
                self.local_map[(o.camera, o.local_id)] = tr.id
