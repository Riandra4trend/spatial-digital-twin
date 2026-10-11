"""Floor-plan import (DT-FR-07): PNG/JPG/PDF/DXF → proposed walls → scaled, aligned and merged into a layout."""
from __future__ import annotations

import logging
from typing import Any

import numpy as np
from sqlalchemy.orm import Session

from ..db import SessionLocal
from ..jobs.queue import JobContext
from ..models import FloorPlanImport, Space
from ..schemas.layout import Layout, Opening, Underlay, Wall, new_id
from ..storage import get_storage

log = logging.getLogger("sdt.floorplans")

MAX_BYTES = 50 * 1024 * 1024
MAGIC = {b"\x89PNG": "png", b"\xff\xd8\xff": "jpg", b"%PDF": "pdf"}


def detect_kind(name: str, data: bytes) -> str:
    for sig, kind in MAGIC.items():
        if data.startswith(sig):
            return kind
    head = data[:2048].decode("latin-1", errors="ignore")
    if name.lower().endswith(".dxf") or ("SECTION" in head and ("HEADER" in head or "ENTITIES" in head)):
        return "dxf"
    raise ValueError("unsupported floor-plan file: use PNG, JPG, PDF or DXF")


def create_import(db: Session, space: Space, name: str, data: bytes, user_id: str | None) -> FloorPlanImport:
    if len(data) > MAX_BYTES:
        raise ValueError("floor-plan files are limited to 50 MB")
    kind = detect_kind(name, data)
    fp = FloorPlanImport(space_id=space.id, kind=kind, file_key="", status="processing", created_by=user_id)
    db.add(fp)
    db.flush()
    fp.file_key = get_storage().put_bytes(f"floorplans/{space.id}/{fp.id}/source.{kind}", data)
    db.commit()
    return fp


def _png_bytes(img: np.ndarray) -> bytes:
    import cv2

    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise ValueError("could not encode image")
    return buf.tobytes()


def parse_floorplan_job(ctx: JobContext) -> dict[str, Any]:
    import cv2

    with SessionLocal() as db:
        fp = db.get(FloorPlanImport, ctx.payload["import_id"])
        space = db.get(Space, fp.space_id)
        private_home = space.is_private_home
        kind, key, space_id = fp.kind, fp.file_key, space.id
    data = get_storage().get_bytes(key)
    result: dict[str, Any] = {"kind": kind}
    ctx.progress(0.1, "reading")
    if kind == "dxf":
        from ..importers.dxf_import import import_dxf

        res = import_dxf(data)
        result.update({"units": "m", "dxf": res.model_dump(mode="json")})
    else:
        if kind == "pdf":
            from ..importers.pdf_import import pdf_to_image

            img = pdf_to_image(data, page=int(ctx.payload.get("page", 0)), dpi=150)
        else:
            arr = np.frombuffer(data, np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if img is None:
                raise ValueError("the image could not be decoded")
        if img.ndim == 2:
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        h, w = img.shape[:2]
        scale = min(1.0, 3000 / max(h, w))
        if scale < 1.0:
            img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
            h, w = img.shape[:2]
        png = _png_bytes(img)
        img_key = get_storage().put_bytes(f"floorplans/{space_id}/{ctx.payload['import_id']}/image.png", png, "image/png")
        result["image"] = {"key": img_key, "width": w, "height": h}
        ctx.progress(0.35, "classical", "detecting walls")
        from ..importers.image_plan import extract_walls_from_image

        classical = extract_walls_from_image(img)
        result["classical"] = classical.model_dump(mode="json") if hasattr(classical, "model_dump") else classical
        ctx.progress(0.65, "gemini", "asking Gemini for a wall proposal")
        try:
            from ..ai.floorplan import propose_from_image
            from ..ai.gemini import GeminiUnavailable

            try:
                result["gemini"] = propose_from_image(png, w, h, private_home=private_home)
            except GeminiUnavailable as e:
                result["gemini_error"] = str(e)
        except ImportError as e:  # pragma: no cover
            result["gemini_error"] = str(e)
    with SessionLocal() as db:
        fp = db.get(FloorPlanImport, ctx.payload["import_id"])
        fp.result = result
        fp.image_key = (result.get("image") or {}).get("key")
        fp.status = "ready"
        db.commit()
    return {"import_id": ctx.payload["import_id"]}


def on_floorplan_job_failed(payload: dict[str, Any], error: str) -> None:
    with SessionLocal() as db:
        fp = db.get(FloorPlanImport, payload.get("import_id"))
        if fp is not None:
            fp.status, fp.error = "failed", error.splitlines()[0][:2000]
            db.commit()


def _affine(px_per_m: float, transform: tuple[float, float, float, float] | None, img_h: int):
    """pixel (u, v) → plan (x, y): scale, flip the image's downward v axis, then an optional similarity."""
    import math

    s = 1.0 / px_per_m
    a, b, c = s, 0.0, 0.0
    d, e, f = 0.0, -s, img_h * s
    if transform:
        k, rot, tx, ty = transform
        cr, sr = math.cos(rot) * k, math.sin(rot) * k
        a, b, c, d, e, f = (cr * a - sr * d, cr * b - sr * e, cr * c - sr * f + tx,
                            sr * a + cr * d, sr * b + cr * e, sr * c + cr * f + ty)
    return a, b, c, d, e, f


def raster_to_layout_parts(source: dict[str, Any], px_per_m: float, img_w: int, img_h: int,
                           transform: tuple[float, float, float, float] | None, selected: list[int] | None,
                           default_thickness: float = 0.15) -> tuple[list[Wall], list[Opening], tuple]:
    """Convert pixel-space walls/doors (classical or Gemini proposal) into metres."""
    import math

    A = _affine(px_per_m, transform, img_h)

    def P(u: float, v: float) -> tuple[float, float]:
        return (round(A[0] * u + A[1] * v + A[2], 4), round(A[3] * u + A[4] * v + A[5], 4))

    segs = source.get("walls") or source.get("segments") or []
    walls: list[Wall] = []
    for i, sg in enumerate(segs):
        if selected is not None and i not in selected:
            continue
        x1, y1, x2, y2 = (float(sg[k]) for k in ("x1", "y1", "x2", "y2"))
        a, b = P(x1, y1), P(x2, y2)
        if math.dist(a, b) < 0.05:
            continue
        t = float(sg.get("thickness_px", 0)) / px_per_m if sg.get("thickness_px") else default_thickness
        walls.append(Wall(id=new_id("wall"), a=a, b=b, thickness=min(max(t, 0.05), 1.0), source="imported",
                          kind="glass" if sg.get("kind") == "glass" else "wall"))
    openings: list[Opening] = []
    for kind_key, kind in (("doors", "door"), ("windows", "window")):
        for d in source.get(kind_key) or []:
            p = P(float(d["x"]), float(d["y"]))
            width = float(d.get("width_px", 0)) / px_per_m
            best, best_dist = None, 0.6
            for w in walls:
                ax, ay = w.a
                bx, by = w.b
                L = w.length
                tpar = max(0.0, min(L, ((p[0] - ax) * (bx - ax) + (p[1] - ay) * (by - ay)) / L))
                qx, qy = ax + (bx - ax) * tpar / L, ay + (by - ay) * tpar / L
                dist = math.dist(p, (qx, qy))
                if dist < best_dist:
                    best, best_dist = (w, tpar), dist
            if best is None or width < 0.3 or width > best[0].length:
                continue
            openings.append(Opening(id=new_id("open"), wall_id=best[0].id, kind=kind, offset=best[1], width=width,
                                    height=2.1 if kind == "door" else 1.4, sill=0.0 if kind == "door" else 0.9,
                                    source="imported"))
    return walls, openings, A


def apply_import(layout: Layout, fp: FloorPlanImport, body: dict[str, Any]) -> Layout:
    from ..geometry.transform import similarity_from_pairs, transform_layout

    result = fp.result or {}
    mode = body.get("mode", "replace_architecture")
    transform = None
    if body.get("alignment"):
        pairs = body["alignment"]
        if len(pairs) < 2:
            raise ValueError("alignment needs at least two point pairs")
    if result.get("kind") == "dxf":
        dxf = result["dxf"]
        lay = Layout.model_validate({"walls": dxf.get("walls", []), "openings": dxf.get("openings", []),
                                     "rooms": dxf.get("rooms", [])})
        if body.get("alignment"):
            src = [tuple(p["from"]) for p in body["alignment"]]
            dst = [tuple(p["to"]) for p in body["alignment"]]
            k, rot, tx, ty = similarity_from_pairs(src, dst, allow_scale=False)
            lay = transform_layout(lay, 1.0, rot, tx, ty)
        walls, openings, rooms = lay.walls, lay.openings, lay.rooms
        underlay = None
    else:
        img = result.get("image") or {}
        src_key = body.get("source", "classical")
        source = result.get(src_key)
        if not isinstance(source, dict):
            raise ValueError(f"no '{src_key}' proposal for this import")
        px_per_m = body.get("px_per_m")
        ref = body.get("reference")
        if ref:
            import math

            px = math.dist(ref["p1"], ref["p2"])
            if px < 5 or float(ref["meters"]) <= 0:
                raise ValueError("the reference line is too short")
            px_per_m = px / float(ref["meters"])
        if not px_per_m or px_per_m <= 0:
            raise ValueError("set the scale: draw a reference line and enter its length")
        if body.get("alignment"):
            # alignment pairs are given as image pixels → plan metres
            A0 = _affine(float(px_per_m), None, int(img["height"]))
            src = [(A0[0] * u + A0[1] * v + A0[2], A0[3] * u + A0[4] * v + A0[5]) for u, v in
                   (p["from"] for p in body["alignment"])]
            dst = [tuple(p["to"]) for p in body["alignment"]]
            transform = similarity_from_pairs(src, dst, allow_scale=bool(body.get("allow_scale", False)))
        walls, openings, A = raster_to_layout_parts(source, float(px_per_m), int(img["width"]), int(img["height"]),
                                                    transform, body.get("selected"))
        rooms = []
        underlay = Underlay(uri=img["key"], width_px=int(img["width"]), height_px=int(img["height"]),
                            transform=A, opacity=float(body.get("opacity", 0.5)))
    if mode == "underlay_only":
        return layout.model_copy(update={"underlay": underlay})
    if mode == "append":
        return layout.model_copy(update={"walls": [*layout.walls, *walls], "openings": [*layout.openings, *openings],
                                         "rooms": [*layout.rooms, *rooms], "underlay": underlay or layout.underlay})
    return layout.model_copy(update={"walls": walls, "openings": openings, "rooms": rooms or [],
                                     "underlay": underlay or layout.underlay})

