"""Change detection (DT-FR-17): compare a newer scan or a CCTV snapshot with the twin and flag moved, added
and removed objects."""
from __future__ import annotations

import math
from typing import Any

import numpy as np
from scipy.optimize import linear_sum_assignment

from ..db import SessionLocal
from ..jobs.queue import JobContext
from ..models import Camera, Scan, Twin, TwinObject
from ..schemas.layout import Layout, normalize_angle


def match_objects(old: list[dict[str, Any]], new: list[dict[str, Any]], gate: float = 1.2, move_tol: float = 0.25,
                  rot_tol_deg: float = 15.0) -> dict[str, Any]:
    """Hungarian matching on position (+ a class-mismatch penalty). Items are dicts with id/category/x/y/rotation."""
    if not old or not new:
        return {"moved": [], "unchanged": [], "added": [o["id"] for o in new], "removed": [o["id"] for o in old]}
    cost = np.full((len(old), len(new)), 1e6)
    for i, a in enumerate(old):
        for j, b in enumerate(new):
            d = math.hypot(a["x"] - b["x"], a["y"] - b["y"])
            if d <= gate:
                cost[i, j] = d + (0.0 if a["category"] == b["category"] else 0.8)
    rows, cols = linear_sum_assignment(cost)
    moved, unchanged = [], []
    mo, mn = set(), set()
    for i, j in zip(rows, cols):
        if cost[i, j] >= 1e6:
            continue
        a, b = old[i], new[j]
        mo.add(i)
        mn.add(j)
        d = math.hypot(a["x"] - b["x"], a["y"] - b["y"])
        dr = abs(math.degrees(normalize_angle(a.get("rotation", 0.0) - b.get("rotation", 0.0))))
        dr = min(dr, abs(180 - dr)) if a["category"] in ("table", "chair") else dr
        entry = {"old_id": a["id"], "new_id": b["id"], "category": a["category"], "distance_m": round(d, 3),
                 "rotation_deg": round(dr, 1), "from": [a["x"], a["y"]], "to": [b["x"], b["y"]]}
        (moved if d > move_tol or dr > rot_tol_deg else unchanged).append(entry)
    return {"moved": moved, "unchanged": unchanged,
            "added": [new[j]["id"] for j in range(len(new)) if j not in mn],
            "removed": [old[i]["id"] for i in range(len(old)) if i not in mo]}


def _layout_items(lay: Layout) -> list[dict[str, Any]]:
    return [{"id": o.id, "category": o.category, "x": o.position[0], "y": o.position[1], "rotation": o.rotation}
            for o in lay.objects]


def change_detection_job(ctx: JobContext) -> dict[str, Any]:
    p = ctx.payload
    with SessionLocal() as db:
        twin = db.get(Twin, p["twin_id"])
        base = Layout.model_validate(twin.layout or {})
        old = _layout_items(base)
        if p.get("scan_id"):
            scan = db.get(Scan, p["scan_id"])
            if scan is None or scan.status not in ("review", "done"):
                raise ValueError("process the new scan first (it must reach the review step)")
            if scan.twin_id and scan.twin_id != twin.id:
                new = [{"id": o.object_key, "category": o.category, "x": o.pose["x"], "y": o.pose["y"],
                        "rotation": o.pose.get("rotation", 0.0)}
                       for o in db.query(TwinObject).filter(TwinObject.twin_id == scan.twin_id)
                       if o.status != "rejected"]
            else:
                rows = ((scan.quality or {}).get("result") or {}).get("objects", [])
                new = [{"id": r["object_key"], "category": r["category"], "x": r["pose"]["x"], "y": r["pose"]["y"],
                        "rotation": r["pose"].get("rotation", 0.0)} for r in rows]
            source = "scan"
        else:
            cam = db.get(Camera, p["camera_id"])
            if cam is None or not (cam.calibration or {}).get("homography"):
                raise ValueError("the camera must be calibrated for change detection")
            new, visible = _camera_objects(cam)
            old = [o for o in old if visible(o["x"], o["y"])]
            source = "camera"
    res = match_objects(old, new)
    res["source"] = source
    res["summary"] = {k: len(v) for k, v in res.items() if isinstance(v, list)}
    return res


def _camera_objects(cam: Camera):  # pragma: no cover - needs RTSP + segmenter
    import cv2
    from shapely.geometry import Point, Polygon

    from ..live.homography import apply_h
    from .masking import get_segmenter

    seg = get_segmenter()
    if not seg.available:
        raise ValueError("camera change detection needs the RF-DETR segmenter on the worker")
    cap = cv2.VideoCapture(cam.rtsp_url)
    ok, frame = cap.read()
    cap.release()
    if not ok:
        raise ValueError("could not read a frame from the camera")
    H = cam.calibration["homography"]
    fd = seg(frame)
    items = []
    for k, det in enumerate(fd.objects):
        x1, y1, x2, y2 = det.box
        fx, fy = apply_h(H, [((x1 + x2) / 2, y2)])[0]
        items.append({"id": f"cam{k}", "category": det.category, "x": float(fx), "y": float(fy), "rotation": 0.0})
    h, w = frame.shape[:2]
    fov = Polygon(apply_h(H, [(0, h), (w, h), (w, h * 0.45), (0, h * 0.45)]))
    return items, lambda x, y: fov.contains(Point(x, y))
