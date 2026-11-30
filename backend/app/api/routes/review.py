"""Phase 6 API: review tasks & reviewer actions, decisions, vendor communications, payment queue, dashboard."""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.security import get_current_user, require_roles
from app.db.session import get_db, get_write_db
from app.models import (AuditLog, DuplicateMatch, ExceptionMemoryUsage, HumanReview, Invoice, InvoiceDocument, ReviewTask, User,
                        Vendor, VendorCommunication)
from app.workflow.stages import STAGE_KEYS
from app.services.review_service import (ReviewError, approve, correct_fields, redecide, reject, release_hold,
                                         request_information)

router = APIRouter()


def _dec(v):
    return str(v) if v is not None else None


def _err(exc: ReviewError):
    return HTTPException(exc.status_code, str(exc))


# ---------------------------------------------------------------------------- review tasks
PRIORITY_RANK = {"high": 1, "medium": 2, "low": 3}  # 1 = most urgent; the queue sorts on this number


def _task_out(db: Session, t: ReviewTask) -> dict[str, Any]:
    inv = db.get(Invoice, t.invoice_id) if t.invoice_id else None
    v = db.get(Vendor, inv.vendor_id) if inv and inv.vendor_id else None
    return {"id": t.id, "task_type": t.task_type, "title": t.title, "status": t.status, "priority": t.priority,
            "priority_rank": PRIORITY_RANK.get(t.priority, 3),
            "assigned_to": t.assigned_to, "reason_codes": t.reason_codes, "required_actions": t.required_actions,
            "description": t.description, "created_at": t.created_at, "resolved_at": t.resolved_at,
            "invoice": {"id": inv.id, "public_id": inv.public_id, "status": inv.status, "invoice_number": inv.invoice_number,
                        "vendor": v.legal_name if v else inv.vendor_name_extracted, "grand_total": _dec(inv.grand_total),
                        "po_number": inv.po_number} if inv else None}


@router.get("/reviews", tags=["review"])
def list_reviews(status_filter: str = Query("open", alias="status", pattern="^(open|in_progress|resolved|active|all)$"),
                 assigned_to: str | None = None, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    q = select(ReviewTask)
    if status_filter == "active":
        q = q.where(ReviewTask.status.in_(("open", "in_progress")))
    elif status_filter != "all":
        q = q.where(ReviewTask.status == status_filter)
    if assigned_to:
        q = q.where(ReviewTask.assigned_to == assigned_to)
    rank = case(*((ReviewTask.priority == p, n) for p, n in PRIORITY_RANK.items()), else_=3)  # numeric, not alphabetical
    tasks = db.scalars(q.order_by(rank, ReviewTask.created_at, ReviewTask.id)).all()
    return {"total": len(tasks), "items": [_task_out(db, t) for t in tasks]}


def _invoice_of(db: Session, task_id: int) -> int:
    t = db.get(ReviewTask, task_id)
    if t is None or t.invoice_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Review task not found")
    return t.invoice_id


@router.get("/reviews/{task_id}", tags=["review"])
def get_review(task_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict[str, Any]:
    t = db.get(ReviewTask, task_id)
    if t is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Review task not found")
    inv = db.get(Invoice, t.invoice_id)
    return {**_task_out(db, t), "decision": inv.decision_report if inv else None,
            "history": _history(db, t.invoice_id), "communications": _comms(db, t.invoice_id)}


class ReasonBody(BaseModel):
    reason: str = Field(min_length=5, max_length=1000)


class ApproveBody(ReasonBody):
    expected_codes: list[str] | None = Field(None, description="Findings the reviewer saw; anything new → 409")


class InfoBody(BaseModel):
    message: str = Field(min_length=5, max_length=2000)


class CorrectBody(BaseModel):
    corrections: dict[str, str] = Field(min_length=1)
    reason: str = Field(min_length=5, max_length=1000)


@router.post("/reviews/{task_id}/approve", tags=["review"])
def review_approve(task_id: int, body: ApproveBody, db: Session = Depends(get_db),
                   user: User = Depends(require_roles("reviewer", "admin"))) -> dict[str, Any]:
    try:
        return approve(_invoice_of(db, task_id), user, body.reason, body.expected_codes)
    except ReviewError as exc:
        raise _err(exc) from exc


@router.post("/reviews/{task_id}/reject", tags=["review"])
def review_reject(task_id: int, body: ReasonBody, db: Session = Depends(get_db),
                  user: User = Depends(require_roles("reviewer", "admin"))) -> dict[str, Any]:
    try:
        return reject(_invoice_of(db, task_id), user, body.reason)
    except ReviewError as exc:
        raise _err(exc) from exc


@router.post("/reviews/{task_id}/request-information", tags=["review"])
def review_request_info(task_id: int, body: InfoBody, db: Session = Depends(get_db),
                        user: User = Depends(require_roles("reviewer", "admin", "ap_clerk"))) -> dict[str, Any]:
    try:
        return request_information(_invoice_of(db, task_id), user, body.message)
    except ReviewError as exc:
        raise _err(exc) from exc


@router.post("/reviews/{task_id}/release-hold", tags=["review"])
def review_release_hold(task_id: int, body: ReasonBody, user: User = Depends(require_roles("reviewer", "admin"))) -> dict[str, Any]:
    """Release a payment hold (approved invoice whose memory basis was revoked). Authority over the amount required."""
    try:
        return release_hold(task_id, user, body.reason)
    except ReviewError as exc:
        raise _err(exc) from exc


@router.post("/reviews/{task_id}/correct-fields", tags=["review"])
def review_correct(task_id: int, body: CorrectBody, db: Session = Depends(get_db),
                   user: User = Depends(require_roles("reviewer", "admin"))) -> dict[str, Any]:
    try:
        return correct_fields(_invoice_of(db, task_id), user, body.corrections, body.reason)
    except ReviewError as exc:
        raise _err(exc) from exc


# ---------------------------------------------------------------------------- decisions & history
@router.get("/invoices/{invoice_id}/decision", tags=["decisions"])
def get_decision(invoice_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict[str, Any]:
    inv = db.get(Invoice, invoice_id)
    if inv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
    return {"invoice_id": inv.id, "public_id": inv.public_id, "status": inv.status, "codes": inv.decision_codes,
            "explanation": inv.explanation, "recommended_action": inv.recommended_action, "decided_by": inv.decided_by,
            "decided_at": inv.decided_at, "report": inv.decision_report}


@router.post("/invoices/{invoice_id}/decision", tags=["decisions"])
def redecide_route(invoice_id: int, user: User = Depends(require_roles("reviewer", "admin"))) -> dict[str, Any]:
    """Re-run the decision rules on the current evidence (e.g. after a memory record or policy changed)."""
    try:
        return redecide(invoice_id, user)
    except ReviewError as exc:
        raise _err(exc) from exc


def _history(db: Session, invoice_id: int) -> list[dict]:
    rows = db.execute(select(HumanReview, User.username).join(User, User.id == HumanReview.reviewer_id)
                      .where(HumanReview.invoice_id == invoice_id).order_by(HumanReview.id)).all()
    return [{"id": h.id, "action": h.action, "reviewer": u, "reason": h.reason, "system_status": h.system_status,
             "system_codes": h.system_codes, "final_status": h.final_status, "field_corrections": h.field_corrections,
             "at": h.created_at} for h, u in rows]


@router.get("/invoices/{invoice_id}/reviews", tags=["review"])
def invoice_reviews(invoice_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict[str, Any]:
    return {"invoice_id": invoice_id, "history": _history(db, invoice_id)}


# ---------------------------------------------------------------------------- vendor communications
def _comm_out(c: VendorCommunication) -> dict[str, Any]:
    f = c.facts or {}
    return {"id": c.id, "invoice_id": c.invoice_id, "vendor_id": c.vendor_id, "template": c.template, "recipient": c.recipient,
            "subject": c.subject, "body": c.body, "status": c.status, "created_by": c.created_by, "approved_by": c.approved_by,
            "approved_at": c.approved_at, "created_at": c.created_at, "updated_at": c.updated_at,
            # draft provenance: who owns the wording, whether it is stale relative to the current findings
            "kind": f.get("kind", "request"), "edited_by": f.get("edited_by"), "outdated": bool(f.get("outdated")),
            "outdated_reason": f.get("outdated_reason"), "codes": f.get("codes", []), "current_codes": f.get("current_codes"),
            "notes": f.get("notes", []), "discarded_reason": f.get("discarded_reason"), "recipient_set_by": f.get("recipient_set_by")}


def _comms(db: Session, invoice_id: int) -> list[dict]:
    return [_comm_out(c) for c in db.scalars(select(VendorCommunication).where(VendorCommunication.invoice_id == invoice_id)
                                             .order_by(VendorCommunication.id))]


@router.get("/communications", tags=["communications"])
def list_comms(invoice_id: int | None = None, status_filter: str | None = Query(None, alias="status"),
               db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict[str, Any]:
    q = select(VendorCommunication)
    if invoice_id:
        q = q.where(VendorCommunication.invoice_id == invoice_id)
    if status_filter:
        q = q.where(VendorCommunication.status == status_filter)
    rows = db.scalars(q.order_by(VendorCommunication.id.desc())).all()
    return {"total": len(rows), "items": [_comm_out(c) for c in rows]}


class CommEdit(BaseModel):
    subject: str | None = Field(None, max_length=300)
    body: str | None = Field(None, max_length=10000)
    recipient: str | None = Field(None, max_length=200)


def _comm(db: Session, comm_id: int) -> VendorCommunication:
    c = db.get(VendorCommunication, comm_id)
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Communication not found")
    return c


@router.patch("/communications/{comm_id}", tags=["communications"])
def edit_comm(comm_id: int, body: CommEdit, db: Session = Depends(get_write_db),
              user: User = Depends(require_roles("reviewer", "admin", "ap_clerk"))) -> dict[str, Any]:
    c = _comm(db, comm_id)
    if c.status != "draft":
        raise HTTPException(status.HTTP_409_CONFLICT, f"Only drafts can be edited (this one is {c.status})")
    for f in ("subject", "body", "recipient"):
        if getattr(body, f) is not None:
            setattr(c, f, getattr(body, f))
    if body.subject is not None or body.body is not None:  # a human now owns the wording; re-decisions won't overwrite it
        f = dict(c.facts or {})
        f["edited_by"] = user.username
        if f.get("outdated"):
            # Re-editing a stale draft is the re-review: it now reflects the findings open at this moment.
            from app.rules.approval_rules import rule
            current = f.get("current_codes") or []
            f.update(outdated=False, outdated_reason=None, codes=current,
                     vendor_codes=sorted(x for x in current if rule(x).vendor_ask), re_reviewed_by=user.username)
        c.facts = f
    if body.recipient is not None:  # a recipient a reviewer typed (e.g. unknown vendor) is kept across re-decisions
        c.facts = {**(c.facts or {}), "recipient_set_by": user.username}
    from app.services import audit
    audit.record(db, "communication_edited", f"Draft #{c.id} edited by {user.username}", invoice_id=c.invoice_id, actor=user.username)
    db.commit()
    return _comm_out(c)


@router.post("/communications/{comm_id}/approve", tags=["communications"])
def approve_comm(comm_id: int, db: Session = Depends(get_write_db),
                 user: User = Depends(require_roles("reviewer", "admin"))) -> dict[str, Any]:
    """Human approval before anything goes to a vendor. No email integration in the prototype:
    'approved' means ready to send; nothing is sent automatically."""
    from app.db.base import utcnow
    from app.services import audit

    c = _comm(db, comm_id)
    if c.status != "draft":
        raise HTTPException(status.HTTP_409_CONFLICT, f"Only drafts can be approved (this one is {c.status})")
    if not c.recipient:
        raise HTTPException(status.HTTP_409_CONFLICT, "Set a recipient before approving (vendor unknown)")
    if (c.facts or {}).get("outdated"):
        raise HTTPException(status.HTTP_409_CONFLICT, "This draft is stale — the invoice's findings changed after it was edited. "
                            "Edit and save it (or discard it) before approving.")
    c.status, c.approved_by, c.approved_at = "approved", user.username, utcnow()
    audit.record(db, "communication_approved", f"Draft #{c.id} to {c.recipient} approved by {user.username} (ready to send; "
                 "not sent automatically)", invoice_id=c.invoice_id, actor=user.username)
    db.commit()
    return _comm_out(c)


@router.post("/communications/{comm_id}/discard", tags=["communications"])
def discard_comm(comm_id: int, db: Session = Depends(get_write_db),
                 user: User = Depends(require_roles("reviewer", "admin", "ap_clerk"))) -> dict[str, Any]:
    c = _comm(db, comm_id)
    if c.status != "draft":
        raise HTTPException(status.HTTP_409_CONFLICT, f"Only drafts can be discarded (this one is {c.status})")
    c.status = "discarded"
    db.commit()
    return _comm_out(c)


# ---------------------------------------------------------------------------- payment queue & dashboard
@router.get("/payments/queue", tags=["payments"])
def payment_queue(db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict[str, Any]:
    rows = db.scalars(select(Invoice).where(Invoice.status == "APPROVED")
                      .order_by(Invoice.due_date.is_(None), Invoice.due_date, Invoice.id)).all()
    # An approval whose basis was later withdrawn (exception memory revoked after the decision) is not
    # silently changed — but it must not be paid without a look: flag it as a payment hold.
    holds: dict[int, list[str]] = {}
    for t in db.scalars(select(ReviewTask).where(ReviewTask.invoice_id.in_([i.id for i in rows] or [0]),
                                                 ReviewTask.status.in_(("open", "in_progress")),
                                                 ReviewTask.task_type == "MEMORY_REVOKED_AFTER_FINAL")):
        holds.setdefault(t.invoice_id, []).append(t.title)
    items = [{"id": i.id, "public_id": i.public_id, "invoice_number": i.invoice_number,
              "vendor": (db.get(Vendor, i.vendor_id).legal_name if i.vendor_id else i.vendor_name_extracted),
              "grand_total": _dec(i.grand_total), "due_date": i.due_date, "approved_by": i.decided_by, "approved_at": i.decided_at,
              "hold": i.id in holds, "hold_reason": "; ".join(holds.get(i.id, [])) or None}
             for i in rows]
    total = sum((i.grand_total or Decimal("0") for i in rows), Decimal("0"))
    held = sum((i.grand_total or Decimal("0") for i in rows if i.id in holds), Decimal("0"))
    return {"note": "Approved invoices awaiting payment. AP Nexus never executes payments.", "count": len(items),
            "total": str(total), "on_hold": len(holds), "total_on_hold": str(held), "items": items}


@router.get("/dashboard/metrics", tags=["dashboard"])
def dashboard(db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict[str, Any]:
    invs = db.scalars(select(Invoice).where(Invoice.status != "SUPERSEDED")).all()
    by_status: dict[str, int] = {}
    for i in invs:
        by_status[i.status] = by_status.get(i.status, 0) + 1

    def total(status_: str | None = None) -> str:
        return str(sum((i.grand_total or Decimal("0") for i in invs if status_ is None or i.status == status_), Decimal("0")))

    codes: dict[str, int] = {}
    for i in invs:
        for c in i.decision_codes or []:
            codes[c] = codes.get(c, 0) + 1
    gate = {"UNREADABLE_DOCUMENT", "MISSING_CRITICAL_FIELDS", "UNREADABLE_FIELDS", "LOW_CONFIDENCE"}
    extracted_ok = sum(1 for i in invs if not gate & set(i.decision_codes or []))
    times = [i.processing_ms for i in invs if i.processing_ms]
    docs_rejected = db.scalar(select(func.count()).select_from(InvoiceDocument).where(InvoiceDocument.validation_status == "rejected")) or 0

    # Stage outcomes across invoices (from each invoice's own pipeline record)
    stage_rows: dict[str, dict[str, Any]] = {}
    for i in invs:
        for s in i.pipeline or []:
            row = stage_rows.setdefault(s["key"], {"key": s["key"], "label": s.get("label", s["key"]), "passed": 0,
                                                   "warning": 0, "failed": 0, "skipped": 0, "other": 0})
            row[s["status"] if s.get("status") in ("passed", "warning", "failed", "skipped") else "other"] += 1
    # Vendors by invoices with open findings (identified vendors only; unidentified grouped)
    vendors: dict[str, dict[str, Any]] = {}
    for i in invs:
        name = db.get(Vendor, i.vendor_id).legal_name if i.vendor_id else "Unidentified vendor"
        v = vendors.setdefault(name, {"vendor": name, "vendor_id": i.vendor_id, "invoices": 0, "with_exceptions": 0,
                                      "rejected": 0, "value": Decimal("0")})
        v["invoices"] += 1
        v["with_exceptions"] += 1 if i.decision_codes else 0
        v["rejected"] += 1 if i.status == "REJECTED" else 0
        v["value"] += i.grand_total or Decimal("0")
    vendor_rows = sorted(vendors.values(), key=lambda v: (-v["with_exceptions"], -v["invoices"], v["vendor"]))
    holds = db.scalar(select(func.count(func.distinct(ReviewTask.invoice_id))).join(Invoice, Invoice.id == ReviewTask.invoice_id)
                      .where(Invoice.status == "APPROVED", ReviewTask.task_type == "MEMORY_REVOKED_AFTER_FINAL",
                             ReviewTask.status.in_(("open", "in_progress")))) or 0
    return {
        "value_by_status": {s: total(s) for s in ("APPROVED", "PENDING", "REJECTED", "PROCESSING")},
        "payment_holds": holds,
        "processing_errors": sum(1 for i in invs if "PROCESSING_ERROR" in (i.decision_codes or [])),
        "stage_outcomes": [stage_rows[k] for k in STAGE_KEYS if k in stage_rows],
        "vendor_exceptions": [{**v, "value": str(v["value"])} for v in vendor_rows[:8]],
        "invoices_total": len(invs), "by_status": by_status,
        "approved": by_status.get("APPROVED", 0), "pending": by_status.get("PENDING", 0), "rejected": by_status.get("REJECTED", 0),
        "duplicates_detected": {"confirmed": db.scalar(select(func.count()).select_from(DuplicateMatch)
                                                       .where(DuplicateMatch.classification == "confirmed")) or 0,
                                "probable": db.scalar(select(func.count()).select_from(DuplicateMatch)
                                                      .where(DuplicateMatch.classification == "probable")) or 0},
        "uploads_rejected": docs_rejected,
        "extraction_success_rate": round(extracted_ok / len(invs), 3) if invs else None,
        "avg_processing_ms": int(sum(times) / len(times)) if times else None,
        "review_backlog": db.scalar(select(func.count()).select_from(ReviewTask).where(ReviewTask.status.in_(("open", "in_progress")))) or 0,
        "total_invoice_value": total(), "amount_awaiting_approval": total("PENDING"), "amount_approved": total("APPROVED"),
        "top_findings": sorted(({"code": k, "count": v} for k, v in codes.items()), key=lambda x: -x["count"])[:8],
        "memory_applications": db.scalar(select(func.count()).select_from(ExceptionMemoryUsage)
                                         .where(ExceptionMemoryUsage.status == "active")) or 0,
        "drafts_awaiting_approval": db.scalar(select(func.count()).select_from(VendorCommunication)
                                              .where(VendorCommunication.status == "draft")) or 0,
        "audit_events": db.scalar(select(func.count()).select_from(AuditLog)) or 0,
    }
