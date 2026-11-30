"""Exception memory: policy, reviewer feedback (create), revoke, usage, per-invoice retrieval results."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import get_current_user, require_roles
from app.db.session import get_db, get_write_db
from app.models import AuditLog, ExceptionMemory, Invoice, InvoiceCheck, User
from app.services import config_service
from app.services.config_service import NEVER_MEMORY_ELIGIBLE
from app.models import ExceptionMemoryUsage
from app.repositories.memory_usage_repo import utilisation
from app.services.exception_memory import (GUARDRAILS, MemoryAuthorityError, MemoryRuleError, create_from_review, label,
                                           revoke)

router = APIRouter(tags=["exception memory"])


@router.get("/exceptions/policy")
def memory_policy(db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict[str, Any]:
    snap = config_service.snapshot(db)
    return {"guardrails": GUARDRAILS, "enabled": snap["memory.enabled"], "auto_apply": snap["memory.auto_apply"],
            "eligible_types": [t for t in snap["memory.eligible_exception_types"] if t not in NEVER_MEMORY_ELIGIBLE],
            "never_eligible": sorted(NEVER_MEMORY_ELIGIBLE), "default_validity_days": snap["memory.default_validity_days"]}


class CreateMemory(BaseModel):
    invoice_id: int
    check_id: int = Field(description="The PRICE_VARIANCE check being resolved")
    reason: str = Field(min_length=10, max_length=1000)
    contract_reference: str | None = Field(None, max_length=60)
    reusable: bool = Field(False, description="Explicit opt-in: may this resolution be reused on future invoices?")
    valid_from: date | None = None
    valid_to: date | None = None
    max_unit_price: str | None = Field(None, description="Ceiling (≤ the price reviewed); defaults to that price")
    restrict_to_po: bool = False
    open_ended: bool = Field(False, description="No end date (administrators only)")
    max_quantity: str | None = Field(None, description="Cap: total units this record may cover across all invoices")
    max_variance_value: str | None = Field(None, description="Cap: total amount above PO price this record may cover")


@router.post("/exceptions", status_code=201)
def create_memory(body: CreateMemory, db: Session = Depends(get_write_db),
                  user: User = Depends(require_roles("reviewer", "admin"))) -> dict[str, Any]:
    def dec(v, name):
        try:
            return Decimal(v) if v not in (None, "") else None
        except InvalidOperation as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{name} is not a number") from exc

    try:
        m = create_from_review(db, invoice_id=body.invoice_id, check_id=body.check_id, user=user, reason=body.reason,
                               contract_reference=body.contract_reference, reusable=body.reusable, valid_from=body.valid_from,
                               valid_to=body.valid_to, open_ended=body.open_ended,
                               max_unit_price=dec(body.max_unit_price, "max_unit_price"), restrict_to_po=body.restrict_to_po,
                               max_quantity=dec(body.max_quantity, "max_quantity"),
                               max_variance_value=dec(body.max_variance_value, "max_variance_value"),
                               default_validity_days=int(config_service.get(db, "memory.default_validity_days")))
    except MemoryAuthorityError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    except MemoryRuleError as exc:
        db.rollback()
        code = status.HTTP_409_CONFLICT if "already covers" in str(exc) else status.HTTP_400_BAD_REQUEST
        raise HTTPException(code, str(exc)) from exc
    db.commit()
    return {"id": m.id, "label": label(m), "reusable": m.reusable, "scope": m.scope, "valid_from": m.valid_from,
            "valid_to": m.valid_to, "item_code": m.item_code, "utilisation": utilisation(db, m)}


class RevokeBody(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


@router.post("/exceptions/{memory_id}/revoke")
def revoke_memory(memory_id: int, body: RevokeBody, db: Session = Depends(get_db),
                  user: User = Depends(require_roles("reviewer", "admin"))) -> dict[str, Any]:
    try:
        out = revoke(memory_id, actor=user.username, reason=body.reason)  # own write-locked transaction
    except MemoryRuleError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return {**out, "status": "revoked"}


@router.get("/exceptions/{memory_id}/usage")
def memory_usage(memory_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict[str, Any]:
    m = db.get(ExceptionMemory, memory_id)
    if m is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Memory record not found")
    events = db.scalars(select(AuditLog).where(AuditLog.event_type.in_(("memory_applied", "memory_created", "memory_revoked")))
                        .order_by(AuditLog.id)).all()
    mine = [e for e in events if (e.data or {}).get("memory_id") == memory_id]
    uses = []
    for e in mine:
        inv = db.get(Invoice, e.invoice_id) if e.invoice_id else None
        uses.append({"at": e.created_at, "event": e.event_type, "message": e.message,
                     "invoice_id": e.invoice_id, "invoice": inv.public_id if inv else None})
    ledger = [{"invoice_id": u.invoice_id, "invoice": db.get(Invoice, u.invoice_id).public_id, "status": u.status,
               "quantity": str(u.quantity), "unit_price": str(u.unit_price), "po_unit_price": str(u.po_unit_price),
               "variance_value": str(u.variance_value), "note": u.note, "at": u.updated_at}
              for u in db.scalars(select(ExceptionMemoryUsage).where(ExceptionMemoryUsage.memory_id == memory_id)
                                  .order_by(ExceptionMemoryUsage.id))]
    return {"id": m.id, "label": label(m), "status": m.status, "times_used": m.times_used, "last_used_at": m.last_used_at,
            "utilisation": utilisation(db, m), "ledger": ledger, "history": uses,
            "revoked": {"at": m.revoked_at, "by": m.revoked_by, "reason": m.revoke_reason} if m.revoked_at else None}


@router.get("/invoices/{invoice_id}/memory")
def invoice_memory(invoice_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict[str, Any]:
    if db.get(Invoice, invoice_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
    rows = db.scalars(select(InvoiceCheck).where(InvoiceCheck.invoice_id == invoice_id,
                                                 InvoiceCheck.check_code == "EXCEPTION_MEMORY").order_by(InvoiceCheck.id)).all()
    return {"invoice_id": invoice_id,
            "lookups": [{"result": r.result, "message": r.message, "applied": (r.evidence or {}).get("applied"),
                         "memory_label": (r.evidence or {}).get("memory_label"),
                         "candidates": (r.evidence or {}).get("candidates", []),
                         "resolves_check_id": (r.evidence or {}).get("resolves_check_id")} for r in rows]}
