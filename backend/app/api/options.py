from __future__ import annotations

import base64
import binascii
import math
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit import audit
from ..db import get_db
from ..geometry.array_tool import array_arc, array_grid, array_line
from ..geometry.diff import diff_layouts
from ..geometry.evaluate import evaluate_layout
from ..jobs.queue import enqueue
from ..library.catalog import get_item
from ..models import Comment, Option, OptionDecision, OptionVersion, Twin, User, Vote
from ..schemas.api import (
    ArrayIn, CommentIn, CommentOut, CompareIn, DecisionIn, GenerateOptionsIn, LayoutSaveIn, NLEditIn, OptionCreateIn,
    OptionDetail, OptionOut, OptionUpdate, OptionVersionOut, ReportIn, VoteIn,
)
from ..schemas.layout import Layout, LayoutObject
from ..security import Principal, get_principal, get_user, require
from ..services.options import create_option, evaluation, metrics_summary, save_layout
from .deps import option_or_404, twin_or_404, unprocessable

router = APIRouter(tags=["options"])


def _out(opt: Option) -> OptionOut:
    o = OptionOut.model_validate(opt)
    o.metrics = metrics_summary(opt)
    return o


def _uid(p: Principal) -> str | None:
    return p.user.id if p.user else None


@router.get("/twins/{twin_id}/options", response_model=list[OptionOut])
def list_options(twin_id: str, include_temporary: bool = False, p: Principal = Depends(get_principal),
                 db: Session = Depends(get_db)) -> list[OptionOut]:
    twin_or_404(db, p, twin_id)
    q = select(Option).where(Option.twin_id == twin_id).order_by(Option.is_baseline.desc(), Option.created_at)
    if not include_temporary:
        q = q.where(Option.is_temporary.is_(False))
    opts = list(db.scalars(q))
    if p.share is not None and p.share.option_ids:
        opts = [o for o in opts if o.id in p.share.option_ids]
    return [_out(o) for o in opts]


@router.post("/twins/{twin_id}/options", response_model=OptionDetail, status_code=201)
def create(twin_id: str, body: OptionCreateIn, p: Principal = Depends(require("option:edit")),
           db: Session = Depends(get_db)) -> OptionDetail:
    twin = twin_or_404(db, p, twin_id)
    if twin.status != "published":
        raise HTTPException(status.HTTP_409_CONFLICT, "publish the twin before creating options")
    if body.parent_option_id:
        parent = option_or_404(db, p, body.parent_option_id)
        if parent.twin_id != twin.id:
            raise unprocessable("the parent option belongs to another twin")
    else:
        parent = db.scalar(select(Option).where(Option.twin_id == twin.id, Option.is_baseline.is_(True)))
    layout = Layout.model_validate(parent.layout if parent else twin.layout)
    opt = create_option(db, twin, body.name, layout, _uid(p), parent_id=parent.id if parent else None, notes=body.notes,
                        message=f"branched from {parent.name}" if parent else "created")
    db.commit()
    return OptionDetail.model_validate(opt)


@router.get("/options/{option_id}", response_model=OptionDetail)
def get_option(option_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> OptionDetail:
    opt = option_or_404(db, p, option_id)
    out = OptionDetail.model_validate(opt)
    out.metrics = metrics_summary(opt)
    return out


@router.patch("/options/{option_id}", response_model=OptionOut)
def update_option(option_id: str, body: OptionUpdate, p: Principal = Depends(require("option:edit")),
                  db: Session = Depends(get_db)) -> OptionOut:
    opt = option_or_404(db, p, option_id)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(opt, k, v)
    db.commit()
    return _out(opt)


@router.delete("/options/{option_id}", status_code=204)
def delete_option(option_id: str, request: Request, p: Principal = Depends(require("option:edit")),
                  db: Session = Depends(get_db)) -> None:
    opt = option_or_404(db, p, option_id)
    if opt.is_baseline:
        raise HTTPException(status.HTTP_409_CONFLICT, "the as-built baseline cannot be deleted")
    for child in db.scalars(select(Option).where(Option.parent_option_id == opt.id)):
        child.parent_option_id = opt.parent_option_id
    db.delete(opt)
    db.commit()
    audit(db, "option.delete", principal=p, request=request, target_type="option", target_id=option_id,
          space_id=opt.space_id)


@router.post("/options/{option_id}/duplicate", response_model=OptionDetail, status_code=201)
def duplicate(option_id: str, body: dict | None = None, p: Principal = Depends(require("option:edit")),
              db: Session = Depends(get_db)) -> OptionDetail:
    src = option_or_404(db, p, option_id)
    twin = db.get(Twin, src.twin_id)
    name = (body or {}).get("name") or f"{src.name} (copy)"
    opt = create_option(db, twin, str(name)[:200], Layout.model_validate(src.layout), _uid(p),
                        parent_id=src.id, notes=src.notes, message=f"duplicated from {src.name} v{src.version}")
    db.commit()
    return OptionDetail.model_validate(opt)


@router.put("/options/{option_id}/layout", response_model=OptionDetail)
def save(option_id: str, body: LayoutSaveIn, p: Principal = Depends(require("option:edit")),
         db: Session = Depends(get_db)) -> OptionDetail:
    opt = option_or_404(db, p, option_id)
    save_layout(db, opt, body.layout, body.base_version, _uid(p), body.message)
    db.commit()
    return OptionDetail.model_validate(opt)


@router.get("/options/{option_id}/versions", response_model=list[OptionVersionOut])
def versions(option_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)):
    option_or_404(db, p, option_id)
    return list(db.scalars(select(OptionVersion).where(OptionVersion.option_id == option_id)
                           .order_by(OptionVersion.version.desc())))


@router.get("/options/{option_id}/versions/{version}")
def get_version(option_id: str, version: int, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> dict:
    option_or_404(db, p, option_id)
    v = db.scalar(select(OptionVersion).where(OptionVersion.option_id == option_id, OptionVersion.version == version))
    if v is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "version not found")
    return {"version": v.version, "layout": v.layout, "message": v.message, "created_at": v.created_at.isoformat()}


@router.post("/options/{option_id}/versions/{version}/restore", response_model=OptionDetail)
def restore_version(option_id: str, version: int, p: Principal = Depends(require("option:edit")),
                    db: Session = Depends(get_db)) -> OptionDetail:
    opt = option_or_404(db, p, option_id)
    v = db.scalar(select(OptionVersion).where(OptionVersion.option_id == option_id, OptionVersion.version == version))
    if v is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "version not found")
    save_layout(db, opt, Layout.model_validate(v.layout), opt.version, _uid(p), f"restored version {version}")
    db.commit()
    return OptionDetail.model_validate(opt)


# ------------------------------------------------------------------------------------------- evaluation
@router.get("/options/{option_id}/evaluation")
def option_evaluation(option_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> dict:
    return evaluation(db, option_or_404(db, p, option_id))


@router.post("/layouts/evaluate")
def evaluate_stateless(layout: Layout, sightlines: bool = True, p: Principal = Depends(get_user)) -> dict:
    """Live validation while editing (nothing is stored)."""
    return evaluate_layout(layout, with_sightlines=sightlines)


@router.post("/options/compare")
def compare(body: CompareIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> dict:
    """2–4 options side by side: metrics per option and what moved/was added/removed versus the first."""
    opts = [option_or_404(db, p, oid) for oid in body.option_ids]
    if len({o.twin_id for o in opts}) != 1:
        raise unprocessable("options must belong to the same twin to be compared")
    base_layout = Layout.model_validate(opts[0].layout)
    out = []
    for o in opts:
        ev = evaluation(db, o, commit=False)
        lay = Layout.model_validate(o.layout)
        out.append({
            "option": _out(o).model_dump(mode="json"),
            "metrics": ev["metrics"],
            "violations": ev["violations"][:200],
            "diff_vs_first": diff_layouts(base_layout, lay) if o is not opts[0] else None,
        })
    db.commit()
    return {"options": out, "baseline_id": opts[0].id}


# ------------------------------------------------------------------------------------------- array tool
@router.post("/options/{option_id}/array")
def make_array(option_id: str, body: ArrayIn, p: Principal = Depends(require("option:edit")),
               db: Session = Depends(get_db)) -> dict:
    """Preview of N objects in a grid / line / arc (DT-FR-32). The client adds them and saves the layout."""
    opt = option_or_404(db, p, option_id)
    lay = Layout.model_validate(opt.layout)
    if body.template_id:
        tpl = lay.object_map().get(body.template_id)
        if tpl is None:
            raise unprocessable("template object not found in the layout")
    elif body.library_id:
        item = get_item(body.library_id)
        if item is None:
            raise unprocessable(f"unknown library item {body.library_id}")
        tpl = LayoutObject(library_id=item.id, category=item.category, position=body.origin, size=item.size,
                           shape=item.shape, seats=item.seats, rotation=body.rotation, label=None)
    else:
        raise unprocessable("template_id or library_id is required")
    try:
        if body.mode == "grid":
            cols = body.cols or max(1, round(math.sqrt(body.count)))
            rows = math.ceil(body.count / cols)
            objs = array_grid(tpl, rows, cols, body.spacing, body.spacing_y if body.spacing_y is not None else body.spacing,
                              origin=body.origin, rotation=body.rotation, spacing_mode=body.spacing_mode, count=body.count)
        elif body.mode == "line":
            objs = array_line(tpl, body.count, body.origin, body.direction, body.spacing, body.spacing_mode, body.rotation)
        else:
            if body.center is None or body.radius is None:
                raise unprocessable("arc arrays need center and radius")
            objs = array_arc(tpl, body.count, body.center, body.radius, body.start_angle, body.end_angle, body.face_center)
    except ValueError as e:
        raise unprocessable(str(e)) from None
    preview = lay.model_copy(update={"objects": [*lay.objects, *objs]})
    ev = evaluate_layout(preview, with_sightlines=False, with_egress=False)
    new_ids = {o.id for o in objs}
    return {"objects": [o.model_dump(mode="json") for o in objs],
            "violations": [v for v in ev["violations"] if new_ids & set(v["element_ids"])],
            "capacity": ev["metrics"]["capacity"]}


# ------------------------------------------------------------------------------------------- collaboration
def _comment_out(c: Comment, db: Session) -> CommentOut:
    out = CommentOut.model_validate(c)
    if c.user_id:
        u = db.get(User, c.user_id)
        out.author = u.name if u else None
    else:
        out.author = f"{c.guest_name or 'Guest'} (guest)"
    return out


@router.get("/options/{option_id}/comments", response_model=list[CommentOut])
def list_comments(option_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    option_or_404(db, p, option_id)
    return [_comment_out(c, db) for c in
            db.scalars(select(Comment).where(Comment.option_id == option_id).order_by(Comment.created_at))]


@router.post("/options/{option_id}/comments", response_model=CommentOut, status_code=201)
def add_comment(option_id: str, body: CommentIn, p: Principal = Depends(require("option:comment")),
                db: Session = Depends(get_db)) -> CommentOut:
    opt = option_or_404(db, p, option_id)
    c = Comment(option_id=opt.id, user_id=_uid(p), body=body.body, anchor=body.anchor,
                guest_name=(body.guest_name or "Guest") if p.share else None,
                share_link_id=p.share.id if p.share else None)
    db.add(c)
    db.commit()
    return _comment_out(c, db)


@router.patch("/comments/{comment_id}", response_model=CommentOut)
def update_comment(comment_id: str, body: dict, p: Principal = Depends(get_user), db: Session = Depends(get_db)):
    c = db.get(Comment, comment_id)
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "comment not found")
    option_or_404(db, p, c.option_id)
    if "resolved" in body:
        c.resolved = bool(body["resolved"])
    if "body" in body:
        if c.user_id != p.user.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "only the author can edit a comment")
        text = str(body["body"]).strip()
        if not text:
            raise unprocessable("comment cannot be empty")
        c.body = text[:5000]
    db.commit()
    return _comment_out(c, db)


@router.delete("/comments/{comment_id}", status_code=204)
def delete_comment(comment_id: str, p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> None:
    c = db.get(Comment, comment_id)
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "comment not found")
    option_or_404(db, p, c.option_id)
    if c.user_id != p.user.id and not p.can("option:approve"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only the author or an approver can delete a comment")
    db.delete(c)
    db.commit()


@router.post("/options/{option_id}/vote")
def vote(option_id: str, body: VoteIn, p: Principal = Depends(require("option:vote")),
         db: Session = Depends(get_db)) -> dict:
    opt = option_or_404(db, p, option_id)
    if p.user is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "votes need a user account")
    v = db.scalar(select(Vote).where(Vote.option_id == opt.id, Vote.user_id == p.user.id))
    if body.value == 0:
        if v is not None:
            db.delete(v)
    elif v is None:
        db.add(Vote(option_id=opt.id, user_id=p.user.id, value=body.value))
    else:
        v.value = body.value
    db.commit()
    return votes(option_id, p, db)


@router.get("/options/{option_id}/votes")
def votes(option_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> dict:
    option_or_404(db, p, option_id)
    up = db.scalar(select(func.count()).select_from(Vote).where(Vote.option_id == option_id, Vote.value > 0)) or 0
    down = db.scalar(select(func.count()).select_from(Vote).where(Vote.option_id == option_id, Vote.value < 0)) or 0
    mine = None
    if p.user is not None:
        v = db.scalar(select(Vote).where(Vote.option_id == option_id, Vote.user_id == p.user.id))
        mine = v.value if v else 0
    return {"up": up, "down": down, "mine": mine}


@router.post("/options/{option_id}/decision")
def decide(option_id: str, body: DecisionIn, request: Request, p: Principal = Depends(require("option:approve")),
           db: Session = Depends(get_db)) -> dict:
    opt = option_or_404(db, p, option_id)
    if opt.is_temporary:
        raise HTTPException(status.HTTP_409_CONFLICT, "temporary what-if options cannot be approved")
    db.add(OptionDecision(option_id=opt.id, user_id=_uid(p), decision=body.decision, note=body.note,
                          option_version=opt.version))
    opt.status = {"approved": "approved", "rejected": "rejected", "changes_requested": "draft"}[body.decision]
    db.commit()
    audit(db, f"option.{body.decision}", principal=p, request=request, target_type="option", target_id=opt.id,
          space_id=opt.space_id, details={"version": opt.version, "note": body.note})
    return {"status": opt.status, "decisions": decisions(option_id, p, db)}


@router.get("/options/{option_id}/decisions")
def decisions(option_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> list[dict]:
    option_or_404(db, p, option_id)
    out = []
    for d in db.scalars(select(OptionDecision).where(OptionDecision.option_id == option_id)
                        .order_by(OptionDecision.created_at.desc())):
        u = db.get(User, d.user_id) if d.user_id else None
        out.append({"decision": d.decision, "note": d.note, "version": d.option_version,
                    "by": u.name if u else None, "at": d.created_at.isoformat()})
    return out


# ------------------------------------------------------------------------------------------- AI & reports
@router.post("/options/{option_id}/nl-edit")
def nl_edit(option_id: str, body: NLEditIn, p: Principal = Depends(require("option:edit")),
            db: Session = Depends(get_db)) -> dict:
    """Natural-language editing (DT-FR-37): returns a preview; the user confirms by saving the layout."""
    from ..ai.nl_edit import plan_and_apply

    opt = option_or_404(db, p, option_id)
    from ..models import Space

    space = db.get(Space, opt.space_id)
    base = body.layout if body.layout is not None else Layout.model_validate(opt.layout)
    result = plan_and_apply(base, body.text, selection=body.selection, allow_cloud=not space.is_private_home)
    return {**result, "base_version": opt.version}


@router.post("/options/report")
def option_report(body: ReportIn, request: Request, p: Principal = Depends(require("export")),
                  db: Session = Depends(get_db)) -> Response:
    """Option report PDF with views, metrics and a written summary (DT-FR-45)."""
    from ..services.reports import build_report

    opts = [option_or_404(db, p, oid) for oid in body.option_ids]
    images: dict[str, list[bytes]] = {}
    for oid, imgs in body.images.items():
        decoded = []
        for b64 in imgs[:4]:
            try:
                raw = base64.b64decode(b64.split(",", 1)[-1], validate=False)
            except (binascii.Error, ValueError):
                raise unprocessable("images must be base64-encoded PNG/JPEG") from None
            if len(raw) > 8 * 1024 * 1024:
                raise unprocessable("each screenshot must be under 8 MB")
            decoded.append(raw)
        images[oid] = decoded
    pdf = build_report(db, opts, images, include_summary=body.include_summary, generated_by=p.label)
    audit(db, "export.report_pdf", principal=p, request=request, target_type="option",
          target_id=",".join(body.option_ids), space_id=opts[0].space_id)
    fname = f"options-report-{datetime.now(timezone.utc):%Y%m%d-%H%M}.pdf"
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@router.post("/twins/{twin_id}/options/generate", status_code=202)
def generate_options(twin_id: str, body: GenerateOptionsIn, p: Principal = Depends(require("option:edit")),
                     db: Session = Depends(get_db)) -> dict:
    """Auto-generate layouts that meet the constraints (DT-FR-46, OR-Tools CP-SAT)."""
    twin = twin_or_404(db, p, twin_id)
    if get_item(body.library_id) is None:
        raise unprocessable(f"unknown library item {body.library_id}")
    if body.base_option_id:
        base = option_or_404(db, p, body.base_option_id)
        if base.twin_id != twin.id:
            raise unprocessable("base option belongs to another twin")
    job = enqueue(db, "options.generate", {"twin_id": twin.id, "user_id": _uid(p), **body.model_dump()},
                  org_id=p.org_id, space_id=twin.space_id)
    return {"job_id": job.id}
