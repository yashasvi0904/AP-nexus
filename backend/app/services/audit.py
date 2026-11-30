"""Append-only audit trail. Callers add events inside their own transaction so an event is
committed if and only if the action it describes is committed."""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.models import AuditLog

log = logging.getLogger("apnexus.audit")


def record(
    db: Session,
    event_type: str,
    message: str,
    *,
    invoice_id: int | None = None,
    document_id: int | None = None,
    job_id: str | None = None,
    stage: str | None = None,
    actor: str = "system",
    data: dict[str, Any] | None = None,
) -> AuditLog:
    entry = AuditLog(
        invoice_id=invoice_id,
        document_id=document_id,
        job_id=job_id,
        event_type=event_type,
        stage=stage,
        actor=actor,
        message=message,
        data=data,
    )
    db.add(entry)
    log.info(message, extra={"data": {"event": event_type, "stage": stage, "document_id": document_id, "invoice_id": invoice_id}})
    return entry
