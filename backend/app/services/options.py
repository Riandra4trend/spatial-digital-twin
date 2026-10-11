"""Options A/B/C (DT-FR-40…42): versioned layouts with optimistic concurrency and cached metrics."""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from ..geometry.evaluate import evaluate_layout
from ..models import Option, OptionVersion, Twin
from ..schemas.layout import Layout


def create_option(db: Session, twin: Twin, name: str, layout: Layout, user_id: str | None, *,
                  parent_id: str | None = None, is_baseline: bool = False, is_temporary: bool = False,
                  notes: str | None = None, message: str | None = None) -> Option:
    data = layout.model_dump(mode="json")
    opt = Option(twin_id=twin.id, space_id=twin.space_id, name=name, parent_option_id=parent_id, layout=data,
                 is_baseline=is_baseline, is_temporary=is_temporary, notes=notes, version=1, created_by=user_id)
    db.add(opt)
    db.flush()
    db.add(OptionVersion(option_id=opt.id, version=1, layout=data, message=message or "created", created_by=user_id))
    return opt


def save_layout(db: Session, opt: Option, layout: Layout, base_version: int, user_id: str | None,
                message: str | None = None, force: bool = False) -> Option:
    if not force and base_version != opt.version:
        raise HTTPException(status.HTTP_409_CONFLICT, {
            "code": "version_conflict",
            "message": f"the option was changed by someone else (now version {opt.version}); reload and reapply",
            "current_version": opt.version,
        })
    if opt.status == "approved" and not force:
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "approved_locked",
                                                       "message": "approved options are locked; duplicate it to edit"})
    data = layout.model_dump(mode="json")
    opt.version += 1
    opt.layout = data
    opt.metrics = None
    opt.metrics_version = None
    db.add(OptionVersion(option_id=opt.id, version=opt.version, layout=data, message=message, created_by=user_id))
    return opt


def evaluation(db: Session, opt: Option, commit: bool = True) -> dict[str, Any]:
    """Metrics + violations for the option's current version (cached until the layout changes)."""
    if opt.metrics is not None and opt.metrics_version == opt.version and "violations_list" in opt.metrics:
        return {"metrics": opt.metrics["metrics"], "violations": opt.metrics["violations_list"],
                "version": opt.version, "cached": True}
    result = evaluate_layout(Layout.model_validate(opt.layout))
    opt.metrics = {"metrics": result["metrics"], "violations_list": result["violations"]}
    opt.metrics_version = opt.version
    if commit:
        db.commit()
    return {"metrics": result["metrics"], "violations": result["violations"], "version": opt.version,
            "cached": False, "elapsed_ms": result["elapsed_ms"]}


def metrics_summary(opt: Option) -> dict[str, Any] | None:
    if not opt.metrics or opt.metrics_version != opt.version:
        return None
    m = opt.metrics["metrics"]
    return {"capacity": m["capacity"], "free_area_m2": m["free_area_m2"], "floor_area_m2": m["floor_area_m2"],
            "violations": m["violations"]}
