"""Audit log for exports, share links, deletions and other sensitive actions (PRD privacy section)."""
from __future__ import annotations

import logging
from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session

from .models import AuditLog

log = logging.getLogger("sdt.audit")


def audit(db: Session, action: str, *, principal=None, request: Request | None = None, target_type: str | None = None,
          target_id: str | None = None, space_id: str | None = None, details: dict[str, Any] | None = None,
          org_id: str | None = None, commit: bool = True) -> AuditLog:
    entry = AuditLog(
        org_id=org_id or (principal.org_id if principal is not None else None),
        user_id=principal.id if principal is not None else None,
        actor=principal.label if principal is not None else None,
        action=action, target_type=target_type, target_id=target_id, space_id=space_id, details=details or {},
        ip=(request.client.host if request is not None and request.client else None),
    )
    db.add(entry)
    if commit:
        db.commit()
    log.info("audit %s by %s on %s/%s", action, entry.actor, target_type, target_id)
    return entry
