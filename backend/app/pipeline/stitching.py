"""Stitching an extra room or floor into an existing twin (DT-FR-16).

The new scan is processed into its own plan frame. A rough placement (from the UI, or identity) is refined by
point-to-plane ICP restricted to yaw + translation (both clouds are gravity aligned); then walls, openings,
rooms and objects are merged. A wall seen from both rooms is kept once and doors found on it are re-attached.
Published twins are never modified in place: the merge creates the next twin version in review.
"""
from __future__ import annotations

import logging
import math
import shutil
from typing import Any

import numpy as np

from ..config import get_settings
from ..db import SessionLocal
from ..jobs.queue import JobContext
from ..models import Scan, Twin, TwinObject
from ..schemas.layout import Layout, Level, new_id, normalize_angle
from ..storage import get_storage
from .geometry3d import estimate_normals, icp_point_to_plane, read_ply_points, voxel_downsample, write_ply

log = logging.getLogger("sdt.stitch")


def _yaw_only(T: np.ndarray) -> np.ndarray:
    yaw = math.atan2(T[1, 0], T[0, 0])
    c, s = math.cos(yaw), math.sin(yaw)
    out = np.eye(4)
    out[:2, :2] = [[c, -s], [s, c]]
    out[:3, 3] = T[:3, 3]
    return out


def _transform_layout(lay: Layout, T: np.ndarray, level_id: str) -> Layout:
    yaw = math.atan2(T[1, 0], T[0, 0])

    def P(p):
        v = T @ np.array([p[0], p[1], 0.0, 1.0])
        return (round(float(v[0]), 4), round(float(v[1]), 4))

    d = lay.model_dump()
    for r in d["rooms"]:
        r["polygon"] = [P(p) for p in r["polygon"]]
        r["level"] = level_id
        r["id"] = new_id("room")
    wall_ids = {}
    for w in d["walls"]:
        old = w["id"]
        w["id"] = new_id("wall")
        wall_ids[old] = w["id"]
        w["a"], w["b"], w["level"] = P(w["a"]), P(w["b"]), level_id
    for op in d["openings"]:
        op["id"] = new_id("open")
        op["wall_id"] = wall_ids[op["wall_id"]]
    for c in d["columns"]:
        c["id"], c["center"], c["level"] = new_id("col"), P(c["center"]), level_id
        c["rotation"] = normalize_angle(c["rotation"] + yaw)
    for st in d["stairs"]:
        st["id"], st["level"] = new_id("stair"), level_id
        st["polygon"] = [P(p) for p in st["polygon"]]
    return Layout.model_validate(d)


def merge_layouts(base: Layout, extra: Layout, tol: float = 0.35) -> tuple[Layout, int]:
    """Append ``extra``; walls of ``extra`` lying along an existing wall are dropped and their openings moved."""
    walls = list(base.walls)
    openings = list(base.openings)
    dropped = 0
    remap: dict[str, tuple[str, float]] = {}
    for w in extra.walls:
        a, b = np.array(w.a), np.array(w.b)
        d = b - a
        L = float(np.linalg.norm(d))
        host = None
        for bw in walls:
            if bw.level != w.level:
                continue
            ba, bb = np.array(bw.a), np.array(bw.b)
            bd = bb - ba
            BL = float(np.linalg.norm(bd))
            u = bd / BL
            if abs(abs(float(np.dot(d / L, u))) - 1) > 0.01:
                continue
            nrm = np.array([-u[1], u[0]])
            if abs(float(np.dot(a - ba, nrm))) > tol or abs(float(np.dot(b - ba, nrm))) > tol:
                continue
            s0, s1 = sorted((float(np.dot(a - ba, u)), float(np.dot(b - ba, u))))
            overlap = max(0.0, min(s1, BL) - max(s0, 0.0))
            if overlap >= 0.7 * L:
                host = (bw, ba, u, float(np.dot(a - ba, u)), float(np.dot(d / L, u)))
                break
        if host is None:
            walls.append(w)
            continue
        dropped += 1
        bw, ba, u, sa, sign = host
        for op in extra.openings:
            if op.wall_id == w.id:
                remap[op.id] = (bw.id, sa + sign * op.offset)
    for op in extra.openings:
        if op.id in remap:
            wid, off = remap[op.id]
            dup = any(o.wall_id == wid and abs(o.offset - off) < max(o.width, op.width) / 2 for o in openings)
            if not dup:
                openings.append(op.model_copy(update={"wall_id": wid, "offset": max(off, 0.0)}))
        else:
            openings.append(op)
    levels = list(base.levels)
    for lv in extra.levels:
        if lv.id not in {x.id for x in levels}:
            levels.append(lv)
    merged = base.model_copy(update={
        "levels": levels, "walls": walls, "openings": openings, "rooms": [*base.rooms, *extra.rooms],
        "columns": [*base.columns, *extra.columns], "stairs": [*base.stairs, *extra.stairs]})
    return Layout.model_validate(merged.model_dump()), dropped


def stitch_scan_job(ctx: JobContext) -> dict[str, Any]:
    p = ctx.payload
    store = get_storage()
    with SessionLocal() as db:
        twin = db.get(Twin, p["twin_id"])
        scan = db.get(Scan, p["scan_id"])
        result = (scan.quality or {}).get("result")
        if result is None:
            raise ValueError("the scan has no processed result to stitch")
        base_layout = Layout.model_validate(twin.layout or {})
        base_points_key = (twin.assets or {}).get("points")
        twin_status, space_id = twin.status, twin.space_id
    level_id = p.get("level_id") or "L0"
    T = np.array(p["transform"], float).reshape(4, 4) if p.get("transform") else np.eye(4)
    work = get_settings().data_dir / "work" / f"stitch_{p['scan_id']}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    try:
        new_P, new_C = read_ply_points(store.local_path(result["assets"]["points"]))
        fit = {"method": "manual" if p.get("transform") else "identity"}
        if base_points_key and p.get("refine", True) and level_id in {lv.id for lv in base_layout.levels}:
            old_P, _ = read_ply_points(store.local_path(base_points_key))
            src, _, _ = voxel_downsample(new_P, 0.06)
            dst, _, _ = voxel_downsample(old_P, 0.06)
            ctx.progress(0.3, "icp", "aligning the new room to the twin")
            T_icp, rms, frac = icp_point_to_plane(src, dst, estimate_normals(dst), T0=T, iters=40, max_dist=0.6)
            if frac > 0.15 and rms < 0.1:
                T = _yaw_only(T_icp)
                fit = {"method": "icp", "rms_m": rms, "overlap": frac}
            else:
                fit = {**fit, "icp_rejected": {"rms_m": rms, "overlap": frac}}
        extra = _transform_layout(Layout.model_validate(result["layout"]), T, level_id)
        if level_id not in {lv.id for lv in base_layout.levels}:
            extra = extra.model_copy(update={"levels": [Level(id=level_id, name=f"Level {level_id}",
                                                              elevation=float(T[2, 3]), height=extra.levels[0].height)]})
        merged, dropped = merge_layouts(base_layout, extra)
        ctx.progress(0.7, "merge", "merging geometry")
        old_P, old_C = read_ply_points(store.local_path(base_points_key)) if base_points_key else (np.zeros((0, 3)), None)
        moved = new_P @ T[:3, :3].T + T[:3, 3]
        allP = np.vstack([old_P, moved])
        allC = None
        if old_C is not None and new_C is not None:
            allC = np.vstack([old_C, new_C])
        with SessionLocal() as db:
            src_twin = db.get(Twin, p["twin_id"])
            if twin_status == "published":
                from ..services.twins import next_twin_version

                target = Twin(space_id=space_id, version=next_twin_version(db, space_id), status="review",
                              source="scan", parent_twin_id=src_twin.id, assets=dict(src_twin.assets or {}),
                              scale_source=src_twin.scale_source, scale_factor=src_twin.scale_factor,
                              dimension_report=src_twin.dimension_report)
                db.add(target)
                db.flush()
                for o in db.query(TwinObject).filter(TwinObject.twin_id == src_twin.id):
                    db.add(TwinObject(twin_id=target.id, object_key=o.object_key, category=o.category,
                                      library_id=o.library_id, label=o.label, pose=o.pose, size=o.size, shape=o.shape,
                                      confidence=o.confidence, size_confidence=o.size_confidence, source=o.source,
                                      status="confirmed", detection=o.detection, crops=o.crops))
            else:
                target = src_twin
            write_ply(work / "points.ply", allP, allC[:, ::-1] if allC is not None else None)
            target.assets = {**(target.assets or {}),
                             "points": store.put_file(f"twins/{target.id}/points.ply", work / "points.ply")}
            target.layout = merged.model_dump(mode="json")
            yaw = math.atan2(T[1, 0], T[0, 0])
            for row in result["objects"]:
                pose = dict(row["pose"])
                v = T @ np.array([pose["x"], pose["y"], 0.0, 1.0])
                pose.update(x=float(v[0]), y=float(v[1]), rotation=normalize_angle(pose["rotation"] + yaw), level=level_id)
                db.add(TwinObject(twin_id=target.id, **{**row, "pose": pose, "object_key": new_id("obj")}))
            scan = db.get(Scan, p["scan_id"])
            scan.twin_id = target.id
            scan.transform = T.reshape(-1).tolist()
            scan.stage = "stitched"
            from ..services.twins import refresh_report

            refresh_report(db, target)
            db.commit()
            return {"twin_id": target.id, "fit": fit, "dropped_duplicate_walls": dropped}
    finally:
        shutil.rmtree(work, ignore_errors=True)
