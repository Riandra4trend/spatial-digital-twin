"""Simulated PRD 1 feed for the live layer (DT-FR-50/51): two overlapping cameras watch the demo café.

Customers walk entrance → order queue → a table → exit; two baristas move behind the counter. Each camera reports
image foot points with its own track ids and pixel noise; both cameras see the middle of the room, so the twin
must fuse duplicates into one avatar per person.

    python scripts/demo_live_feed.py --base http://localhost:8000 --email manager@demo.local --password demo12345

The script calibrates the seeded cameras (``cam-counter`` / ``cam-seating``) with a known homography and creates an
ingest API key, then streams at ~5 Hz until interrupted.
"""
from __future__ import annotations

import argparse
import math
import random
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

PX_PER_M = 100.0
CAMS = {  # floor x-range each camera sees (metres); image = floor * 100 px, y flipped
    "cam-counter": (5.0, 14.0),
    "cam-seating": (0.0, 9.0),
}


def floor_to_image(x: float, y: float) -> tuple[float, float]:
    return x * PX_PER_M, 1000.0 - y * PX_PER_M


@dataclass
class Person:
    pid: int
    role: str
    path: list[tuple[float, float, float]]  # (x, y, dwell seconds at the point)
    speed: float = 1.1
    leg: int = 0
    pos: tuple[float, float] = (7.0, 0.4)
    wait: float = 0.0
    done: bool = False
    local_ids: dict[str, str] = field(default_factory=dict)

    def step(self, dt: float) -> None:
        if self.done:
            return
        if self.wait > 0:
            self.wait -= dt
            return
        if self.leg >= len(self.path):
            self.done = True
            return
        tx, ty, dwell = self.path[self.leg]
        dx, dy = tx - self.pos[0], ty - self.pos[1]
        d = math.hypot(dx, dy)
        if d < 0.05:
            self.leg += 1
            self.wait = dwell
            return
        s = min(self.speed * dt, d)
        self.pos = (self.pos[0] + dx / d * s, self.pos[1] + dy / d * s)


TABLES = [(1.2, 2.5), (3.9, 2.5), (9.3, 2.5), (12.0, 2.5), (1.2, 5.1), (3.9, 5.1), (9.3, 5.1), (12.0, 5.1)]


def new_customer(pid: int) -> Person:
    tx, ty = random.choice(TABLES)
    seat = (tx + random.uniform(-0.6, 0.6), ty + random.choice([-0.7, 0.7]))
    path = [(7.0, 1.6, 0), (9.3, 6.9 + random.uniform(0, 1.0), random.uniform(20, 60)), (9.3, 7.9, random.uniform(8, 20)),
            (seat[0], seat[1], random.uniform(60, 240)), (7.0, 1.0, 0), (7.0, -0.3, 0)]
    return Person(pid, "customer", path, speed=random.uniform(0.9, 1.3), pos=(7.0, 0.2))


def new_barista(pid: int, x0: float) -> Person:
    path = []
    for _ in range(200):
        path.append((x0 + random.uniform(-1.2, 1.2), 9.3 + random.uniform(-0.15, 0.15), random.uniform(2, 8)))
    return Person(pid, "employee", path, speed=0.8, pos=(x0, 9.3))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--email", default="manager@demo.local")
    ap.add_argument("--password", default="demo12345")
    ap.add_argument("--space", help="space id (default: the first café)")
    ap.add_argument("--hz", type=float, default=5.0)
    ap.add_argument("--arrivals-per-min", type=float, default=2.0)
    args = ap.parse_args()
    api = args.base.rstrip("/") + "/api/v1"
    c = httpx.Client(timeout=15)
    tok = c.post(f"{api}/auth/login", json={"email": args.email, "password": args.password}).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    spaces = c.get(f"{api}/spaces", headers=h).json()
    space = next((s for s in spaces if s["id"] == args.space or (not args.space and s["type"] == "cafe")), None)
    if space is None:
        sys.exit("no café space found — run python -m app.seed first")
    cams = {cam["external_id"]: cam for cam in c.get(f"{api}/spaces/{space['id']}/cameras", headers=h).json()}
    for ext in CAMS:
        if ext not in cams:
            cams[ext] = c.post(f"{api}/spaces/{space['id']}/cameras", headers=h,
                               json={"name": ext, "external_id": ext, "image_size": [1400, 1000]}).json()
        floor = [(0, 0), (14, 0), (14, 10), (0, 10)]
        img = [floor_to_image(x, y) for x, y in floor]
        r = c.post(f"{api}/cameras/{cams[ext]['id']}/calibrate/manual", headers=h,
                   json={"image_points": img, "floor_points": floor})
        r.raise_for_status()
    key = c.post(f"{api}/api-keys", headers=h, json={"name": "demo live feed", "scopes": ["live:ingest"],
                                                      "space_id": space["id"]}).json()["key"]
    k = {"Authorization": f"Bearer {key}"}
    print(f"streaming to '{space['name']}' — open the Live page; Ctrl+C to stop")
    people: list[Person] = [new_barista(1, 6.5), new_barista(2, 8.0)]
    pid = 3
    dt = 1.0 / args.hz
    while True:
        t0 = time.time()
        if random.random() < args.arrivals_per_min / 60.0 * dt:  # Poisson arrivals: rate per second × tick
            people.append(new_customer(pid))
            pid += 1
        for p in people:
            p.step(dt)
        people = [p for p in people if not p.done]
        now = datetime.now(timezone.utc).isoformat()
        frames = []
        for ext, (x0, x1) in CAMS.items():
            dets = []
            for p in people:
                if not x0 <= p.pos[0] <= x1:
                    continue
                u, v = floor_to_image(p.pos[0] + random.gauss(0, 0.05), p.pos[1] + random.gauss(0, 0.05))
                dets.append({"track_id": p.local_ids.setdefault(ext, f"{ext}-{p.pid}"), "foot": [u, v], "role": p.role,
                             "confidence": 0.9})
            frames.append({"camera_id": ext, "t": now, "detections": dets})
        try:
            r = c.post(f"{api}/live/ingest", headers=k, json={"space_id": space["id"], "frames": frames})
            if r.status_code != 200:
                print("ingest failed:", r.status_code, r.text[:200])
        except httpx.HTTPError as e:
            print("ingest error:", e)
        time.sleep(max(0.0, dt - (time.time() - t0)))


if __name__ == "__main__":
    main()
