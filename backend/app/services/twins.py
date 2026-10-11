"""Twin lifecycle: manual twins (phase 1), review and publishing of scanned twins, scale correction."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..geometry.transform import scale_factor_from_reference, transform_layout
from ..library.catalog import get_item
from ..models import Option, Space, TrainingSample, Twin, TwinObject
from ..schemas.layout import Layout, LayoutObject, empty_layout
from .dimensions import dimension_report
from .options import create_option


def next_twin_version(db: Session, space_id: str) -> int:
    return int(db.scalar(select(func.max(Twin.version)).where(Twin.space_id == space_id)) or 0) + 1


def create_manual_twin(db: Session, space: Space, layout: Layout | None, user_id: str | None,
                       source: str = "manual") -> tuple[Twin, Option]:
    lay = layout or empty_layout(space.type)
    if lay.space_type == "other" and space.type != "other":
        lay = lay.model_copy(update={"space_type": space.type})
    twin = Twin(space_id=space.id, version=next_twin_version(db, space.id), status="published", source=source,
                layout=lay.model_dump(mode="json"), scale_source="manual" if source == "manual" else source,
                published_at=datetime.now(timezone.utc), created_by=user_id,
                dimension_report=dimension_report(lay, scale_source="manual"))
    db.add(twin)
    db.flush()
    _archive_older(db, space.id, twin.id)
    baseline = create_option(db, twin, "As-built", lay, user_id, is_baseline=True, message="initial layout")
    db.commit()
    return twin, baseline


def _archive_older(db: Session, space_id: str, keep_id: str) -> None:
    for t in db.scalars(select(Twin).where(Twin.space_id == space_id, Twin.id != keep_id,
                                           Twin.status == "published")):
        t.status = "archived"


# ------------------------------------------------------------------------------------------- review
def object_to_layout(o: TwinObject) -> LayoutObject:
    item = get_item(o.library_id)
    pose = o.pose or {}
    w, d, h = (float(v) for v in o.size)
    return LayoutObject(
        id=o.object_key, level=pose.get("level", "L0"), library_id=o.library_id if item else None,
        category=o.category, label=o.label or (item.name if item else None),
        position=(float(pose.get("x", 0.0)), float(pose.get("y", 0.0))), elevation=max(float(pose.get("z", 0.0)), 0.0),
        rotation=float(pose.get("rotation", 0.0)), size=(w, d, h), shape=o.shape if o.shape in ("box", "round") else "box",
        seats=item.seats if item else (1 if o.category in ("chair", "stool") else 0),
        source="detected" if o.source == "detected" else "drawn", confidence=o.confidence,
        scan_block=(o.detection or {}).get("scan_block"),
        material={"color": item.color} if item else {"color": (o.detection or {}).get("color", "#b0bec5")},
    )


def assemble_layout(twin: Twin, objects: list[TwinObject]) -> Layout:
    base = Layout.model_validate(twin.layout or {})
    objs = [object_to_layout(o) for o in objects if o.status != "rejected"]
    return base.model_copy(update={"objects": objs})


def record_training(db: Session, org_id: str, twin: Twin, obj: TwinObject | None, kind: str, before: dict,
                    after: dict, user_id: str | None) -> None:
    db.add(TrainingSample(org_id=org_id, twin_id=twin.id, twin_object_id=obj.id if obj else None, kind=kind,
                          before=before, after=after, crops=list(obj.crops) if obj else [], created_by=user_id))


def refresh_report(db: Session, twin: Twin) -> dict[str, Any]:
    objects = list(db.scalars(select(TwinObject).where(TwinObject.twin_id == twin.id)))
    lay = assemble_layout(twin, objects)
    conf = {o.object_key: o.size_confidence or o.confidence for o in objects}
    prev = twin.dimension_report or {}
    twin.dimension_report = {
        **dimension_report(lay, scale_source=twin.scale_source or "unknown",
                           geometry_confidence=float(prev.get("geometry_confidence", 1.0)), object_confidence=conf),
        "geometry_confidence": prev.get("geometry_confidence", 1.0),
        "auto_converted_share": prev.get("auto_converted_share"),
        "quality": prev.get("quality"),
    }
    return twin.dimension_report


def publish_twin(db: Session, twin: Twin, user_id: str | None) -> tuple[Twin, Option]:
    objects = list(db.scalars(select(TwinObject).where(TwinObject.twin_id == twin.id)))
    now = datetime.now(timezone.utc)
    for o in objects:
        if o.status == "pending":
            o.status = "confirmed"
            o.reviewed_by, o.reviewed_at = user_id, now
    lay = assemble_layout(twin, objects)
    twin.layout = lay.model_dump(mode="json")
    refresh_report(db, twin)
    twin.status, twin.published_at = "published", now
    _archive_older(db, twin.space_id, twin.id)
    baseline = db.scalar(select(Option).where(Option.twin_id == twin.id, Option.is_baseline.is_(True)))
    if baseline is None:
        baseline = create_option(db, twin, "As-built", lay, user_id, is_baseline=True, message="published scan")
    else:
        from .options import save_layout

        save_layout(db, baseline, lay, baseline.version, user_id, "re-published scan", force=True)
    db.commit()
    return twin, baseline


def apply_scale_correction(db: Session, twin: Twin, p1, p2, true_length: float, user_id: str | None,
                           org_id: str) -> float:
    """Rescale the twin so the distance p1–p2 equals ``true_length`` (DT-FR-03 reference distance)."""
    factor = scale_factor_from_reference(p1, p2, true_length)
    if not 0.5 <= factor <= 2.0:
        raise ValueError(f"the correction factor {factor:.3f} is implausible; check the two points and the length")
    lay = Layout.model_validate(twin.layout or {})
    twin.layout = transform_layout(lay, scale=factor, scale_heights=True).model_dump(mode="json")
    for o in db.scalars(select(TwinObject).where(TwinObject.twin_id == twin.id)):
        pose = dict(o.pose or {})
        for k in ("x", "y", "z"):
            if k in pose:
                pose[k] = float(pose[k]) * factor
        o.pose = pose
        o.size = [float(v) * factor for v in o.size]
    assets = dict(twin.assets or {})
    T = np.array(assets.get("transform") or np.eye(4).tolist(), dtype=float)
    S = np.diag([factor, factor, factor, 1.0])
    assets["transform"] = (S @ T).tolist()
    twin.assets = assets
    twin.scale_factor = float(twin.scale_factor or 1.0) * factor
    twin.scale_source = "reference_distance"
    record_training(db, org_id, twin, None, "dimension", {"measured": float(np.linalg.norm(np.subtract(p1, p2)))},
                    {"true": true_length, "factor": factor}, user_id)
    refresh_report(db, twin)
    db.commit()
    return factor
