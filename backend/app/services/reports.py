"""Option report PDF (DT-FR-45): views, metrics, comparison and a written summary."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..ai.summaries import option_facts, summarize_options
from ..models import Comment, Option, OptionDecision, Space, User, Vote
from ..schemas.layout import Layout
from .options import evaluation


def build_report(db: Session, options: list[Option], images: dict[str, list[bytes]], *, include_summary: bool,
                 generated_by: str | None) -> bytes:
    from ..exporters.report_pdf import build_option_report

    space = db.get(Space, options[0].space_id)
    items, facts = [], []
    for o in options:
        ev = evaluation(db, o, commit=False)
        comments = []
        for c in db.scalars(select(Comment).where(Comment.option_id == o.id).order_by(Comment.created_at)):
            u = db.get(User, c.user_id) if c.user_id else None
            comments.append({"author": u.name if u else f"{c.guest_name or 'Guest'} (guest)", "body": c.body,
                             "created_at": c.created_at.isoformat()})
        up = db.scalar(select(func.count()).select_from(Vote).where(Vote.option_id == o.id, Vote.value > 0)) or 0
        down = db.scalar(select(func.count()).select_from(Vote).where(Vote.option_id == o.id, Vote.value < 0)) or 0
        dec = db.scalar(select(OptionDecision).where(OptionDecision.option_id == o.id)
                        .order_by(OptionDecision.created_at.desc()))
        decision = None
        if dec is not None:
            du = db.get(User, dec.user_id) if dec.user_id else None
            decision = {"decision": dec.decision, "note": dec.note, "by": du.name if du else None,
                        "at": dec.created_at.isoformat(), "version": dec.option_version}
        items.append({"name": o.name, "status": o.status, "layout": Layout.model_validate(o.layout),
                      "metrics": ev["metrics"], "violations": ev["violations"], "images": images.get(o.id, []),
                      "comments": comments, "votes": {"up": up, "down": down}, "decision": decision})
        facts.append(option_facts(o.name, ev["metrics"]))
    db.commit()
    summary = None
    if include_summary:
        summary, engine = summarize_options(facts, private_home=space.is_private_home)
        if engine == "rules":
            summary += " (Summary generated from the metrics without AI.)"
    comparison = [{k: v for k, v in f.items() if k != "violations_by_rule"} for f in facts]
    return build_option_report(space_name=space.name, options=items, comparison=comparison, summary_text=summary,
                               generated_by=generated_by)
