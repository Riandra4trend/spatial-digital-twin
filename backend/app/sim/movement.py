"""Crowd/evacuation check at the simulated peak occupancy.

The discrete-event templates move people along shortest paths with a density-dependent speed (grid model, see
:mod:`app.sim.crowd`). This module adds an evacuation check for the busiest moment of the scenario:

* **Grid model** (always available): the peak number of people is placed on seats first, then on standing places
  (queue slots, waiting areas, service points, standing areas). Each person walks the shortest walkable path to
  the nearest exit at 1.2 m/s and passes the door at 1.3 persons per metre of clear width per second (SFPE
  specific flow; clear width = door width − 0.15 m, at least 0.5 m). People queue at the door in order of arrival;
  the evacuation time is when the last person is through. Fire exits count here even though customers do not use
  them in normal operation.
* **JuPedSim** (optional, LGPL, only when the ``jupedsim`` package is installed and ``movement="jupedsim"``): the
  same people in JuPedSim's collision-free speed model on the walkable floor polygon. Any error falls back to the
  grid model. This path uses the JuPedSim 1.x API (``Simulation``, ``add_exit_stage``, ``add_journey``,
  ``CollisionFreeSpeedModelAgentParameters``) and is not exercised by the test suite when the package is absent.
"""
from __future__ import annotations

import math
from typing import Any

from ..schemas.layout import Layout
from .geometry import SimGeometry

WALK_SPEED = 1.2
DOOR_FLOW = 1.3
DOOR_FRAME = 0.15
MAX_JPS_TIME_S = 1800.0


def jupedsim_available() -> bool:
    try:
        import jupedsim  # noqa: F401
    except Exception:
        return False
    return True


def occupant_positions(geom: SimGeometry, n: int) -> list[tuple[int, tuple[float, float]]]:
    """``n`` people as (node they walk from, position): seats first, then standing places."""
    out: list[tuple[int, tuple[float, float]]] = []
    for g in geom.seat_groups:
        for pos in g.seats:
            if len(out) >= n:
                return out
            out.append((g.node, pos))
    standing: list[tuple[int, tuple[float, float]]] = []
    for st in geom.stations:
        standing.append((st.node, geom.node_pos[st.node]))
        standing += [(s, geom.node_pos[s]) for s in st.slots]
        standing += [(st.node, p) for p in st.spots]
    if geom.standing_node is not None:
        standing += [(geom.standing_node, p) for p in geom.standing_spots]
    standing += [(e, geom.node_pos[e]) for e in geom.entrances]
    k = 0
    while len(out) < n and standing:
        out.append(standing[k % len(standing)])
        k += 1
    return out


def grid_evacuation(geom: SimGeometry, occupants: list[tuple[int, tuple[float, float]]]) -> dict[str, Any]:
    model = (f"Shortest path to the nearest exit at {WALK_SPEED} m/s, door flow {DOOR_FLOW} p/m/s of clear width "
             f"(door width − {DOOR_FRAME} m).")
    if not geom.exits:
        return {"engine": "grid", "occupants": len(occupants), "evacuation_s": None, "exits": [], "model": model,
                "warnings": ["No exit is reachable from inside; mark exits on the plan."]}
    arrivals: dict[int, list[float]] = {i: [] for i in range(len(geom.exits))}
    travel: dict[int, float] = {i: 0.0 for i in range(len(geom.exits))}
    for node, pos in occupants:
        px, py = geom.node_pos[node]
        offset = math.hypot(pos[0] - px, pos[1] - py)
        best, best_d = 0, math.inf
        for i, ex in enumerate(geom.exits):
            d = float(geom.dist[node, ex.node])
            if d < best_d:
                best, best_d = i, d
        if not math.isfinite(best_d):
            continue
        d = best_d + offset
        arrivals[best].append(d / WALK_SPEED)
        travel[best] = max(travel[best], d)
    exits_out = []
    total = 0.0
    for i, ex in enumerate(geom.exits):
        clear = max(ex.width - DOOR_FRAME, 0.5)
        per_person = 1.0 / (DOOR_FLOW * clear)
        t = 0.0
        for a in sorted(arrivals[i]):
            t = max(t, a) + per_person
        total = max(total, t)
        exits_out.append({"exit": ex.label, "occupants": len(arrivals[i]), "clear_width_m": round(clear, 2),
                          "max_travel_m": round(travel[i], 1), "done_s": round(t, 1)})
    return {"engine": "grid", "occupants": len(occupants), "evacuation_s": round(total, 1),
            "evacuation_min": round(total / 60.0, 2), "exits": exits_out, "model": model, "warnings": []}


def jupedsim_evacuation(layout: Layout, geom: SimGeometry, occupants: list[tuple[int, tuple[float, float]]],
                        max_time_s: float = MAX_JPS_TIME_S) -> dict[str, Any]:
    """Agent-based evacuation with JuPedSim (raises if unavailable or on any API mismatch)."""
    import jupedsim as jps
    from shapely.geometry import MultiPolygon, Point, box

    from ..geometry.context import EvalContext

    walkable = EvalContext(layout, geom.level_id).geo.walkable
    if isinstance(walkable, MultiPolygon):
        walkable = max(walkable.geoms, key=lambda p: p.area)
    inner = walkable.buffer(-0.2)
    sim = jps.Simulation(model=jps.CollisionFreeSpeedModel(), geometry=walkable, dt=0.05)
    stages, journeys = [], []
    for ex in geom.exits:
        x, y = geom.node_pos[ex.node]
        area = box(x - 0.3, y - 0.3, x + 0.3, y + 0.3).intersection(walkable)
        sid = sim.add_exit_stage(area)
        stages.append(sid)
        journeys.append(sim.add_journey(jps.JourneyDescription([sid])))
    placed: list[tuple[float, float]] = []
    for node, (x0, y0) in occupants:
        best = min(range(len(geom.exits)), key=lambda i: float(geom.dist[node, geom.exits[i].node]))
        spot = None
        for ring in range(0, 12):
            r = 0.45 * ring
            for k in range(max(1, 6 * ring)):
                a = 2 * math.pi * k / max(1, 6 * ring)
                p = (x0 + r * math.cos(a), y0 + r * math.sin(a))
                if inner.contains(Point(p)) and all(math.dist(p, q) >= 0.45 for q in placed):
                    spot = p
                    break
            if spot is not None:
                break
        if spot is None:
            continue
        placed.append(spot)
        sim.add_agent(jps.CollisionFreeSpeedModelAgentParameters(
            journey_id=journeys[best], stage_id=stages[best], position=spot, desired_speed=WALK_SPEED, radius=0.2))
    while sim.agent_count() > 0 and sim.elapsed_time() < max_time_s:
        sim.iterate()
    t = float(sim.elapsed_time())
    remaining = int(sim.agent_count())
    warnings = [] if remaining == 0 else [f"{remaining} people had not left after {max_time_s / 60:.0f} min."]
    if len(placed) < len(occupants):
        warnings.append(f"{len(occupants) - len(placed)} people could not be placed on free floor.")
    return {"engine": "jupedsim", "occupants": len(placed), "evacuation_s": round(t, 1),
            "evacuation_min": round(t / 60.0, 2), "remaining": remaining,
            "model": "JuPedSim collision-free speed model, desired speed 1.2 m/s, radius 0.2 m.",
            "warnings": warnings}


def crowd_check(geom: SimGeometry, occupants: int, engine: str = "grid", layout: Layout | None = None
                ) -> dict[str, Any]:
    """Evacuation estimate for ``occupants`` people (usually the median peak occupancy)."""
    people = occupant_positions(geom, max(0, int(occupants)))
    result = grid_evacuation(geom, people)
    if engine != "jupedsim":
        return result
    if not jupedsim_available() or layout is None:
        result["warnings"].append("JuPedSim is not installed; the grid model was used.")
        return result
    try:
        jps_result = jupedsim_evacuation(layout, geom, people)
    except Exception as exc:  # optional engine: any failure falls back to the grid model
        result["warnings"].append(f"JuPedSim failed ({type(exc).__name__}: {exc}); the grid model was used.")
        return result
    jps_result["grid_estimate_s"] = result["evacuation_s"]
    jps_result["exits"] = result["exits"]
    return jps_result
