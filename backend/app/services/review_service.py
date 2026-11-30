"""Human-in-the-loop actions on PENDING invoices: approve, reject, request information, correct fields.

Every action writes an append-only `human_reviews` row holding the system's status and findings at the
time AND the reviewer's outcome — the original evidence is never overwritten; findings a reviewer
overrides are marked `resolved_by = "review:<id>"`.

Approval rules:
  * only PENDING invoices; only OVERRIDABLE findings may be open (blocking ones need a change first)
  * reviewer authority: administrator, or approval limit ≥ invoice grand total (refusals are audited)
  * every memory-based resolution must still be valid (decision-time revocation guard)
  * the PO balance must be reserved (attempted transactionally if it is not)
  * concurrency: the PENDING → APPROVED transition is a conditional update, so two reviewers cannot
    both approve; no database lock is held while the reservation takes its own lock.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select, update

from app.db.base import utcnow
from app.db.session import ReadSession, SessionLocal
from app.models import ExtractionResult, HumanReview, Invoice, InvoiceCheck, PoAllocation, ReconciliationResult, ReviewTask, User
from app.repositories.allocation_repo import reserve
from app.rules.approval_rules import blockers, rule
from app.schemas.extraction import FIELD_LABELS, FieldValue
from app.services import audit, config_service
from app.services.communication_service import upsert_draft
from app.services.decision_engine import apply_status, explain, latest_checks, open_findings
from app.services.exception_memory import resolution_problems
from app.services.extraction_service import _normalise
from app.utils.normalize import normalize_invoice_number

EDITABLE = {"invoice_number", "invoice_date", "due_date", "po_number", "vendor_gstin", "buyer_gstin", "vendor_name",
            "currency", "place_of_supply", "subtotal", "taxable_value", "discount", "freight", "cgst", "sgst", "igst",
            "round_off", "grand_total"}
COLUMN = {"vendor_name": "vendor_name_extracted", "vendor_gstin": "vendor_gstin_extracted", "buyer_gstin": "buyer_gstin_extracted"}


class ReviewError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def _codes(db, inv: Invoice) -> tuple[list[InvoiceCheck], list[str]]:
    checks = latest_checks(db, inv.id)
    codes = sorted({c.finding_code for c in open_findings(checks)} | set(inv.decision_codes or []))
    return checks, codes


def _review_row(db, inv: Invoice, user: User, action: str, reason: str | None, system_codes: list[str],
                final_status: str | None, corrections: list[dict] | None = None) -> HumanReview:
    task = db.scalar(select(ReviewTask).where(ReviewTask.invoice_id == inv.id, ReviewTask.status.in_(("open", "in_progress"))))
    hr = HumanReview(review_task_id=task.id if task else None, invoice_id=inv.id, reviewer_id=user.id, action=action,
                     reason=reason, field_corrections=corrections or [], system_status=inv.status, system_codes=system_codes,
                     final_status=final_status)
    db.add(hr)
    db.flush()
    return hr


def _authorised(user: User, amount: Decimal | None) -> tuple[bool, str]:
    if user.role == "admin":
        return True, "administrator"
    if user.approval_limit is None:
        return False, "you have no approval limit"
    if amount is not None and amount > user.approval_limit:
        from app.utils.money import format_inr
        return False, f"invoice total {format_inr(amount)} exceeds your approval limit {format_inr(user.approval_limit)}"
    return True, "within approval limit"


class _Denied(ReviewError):
    """Authority refusal — audited."""


def _claim(db, invoice_id: int, action: str, transient: str = "PENDING") -> Invoice:
    """Take the invoice for this action: a conditional UPDATE on status = PENDING as the transaction's
    FIRST statement, so it holds the write lock (SQLite) / row lock (PostgreSQL) before anything is read.
    Every guard is then evaluated on this locked, current row — never on an earlier read."""
    res = db.execute(update(Invoice).where(Invoice.id == invoice_id, Invoice.status == "PENDING").values(status=transient))
    if res.rowcount != 1:
        db.rollback()
        cur = db.get(Invoice, invoice_id)
        if cur is None:
            raise ReviewError(404, "Invoice not found")
        raise ReviewError(409, f"Only PENDING invoices can be {action} (this one is {cur.status}) — reload and try again")
    inv = db.get(Invoice, invoice_id)
    inv.status = "PENDING"  # the system status the review row records; the action sets the outcome
    return inv


def _approval_guard(db, inv: Invoice, user: User) -> dict[str, Any]:
    """Every approval precondition, on current data. Raises ReviewError (or _Denied for authority)."""
    _, codes = _codes(db, inv)
    blocked = blockers(codes)
    if blocked:
        raise ReviewError(409, "Cannot approve while these are open: " + ", ".join(
            f"{c} ({rule(c).label} — {'; '.join(rule(c).actions)})" for c in blocked))
    ok, why = _authorised(user, inv.grand_total)
    if not ok:
        raise _Denied(403, why)
    problems = resolution_problems(db, inv.id)
    if problems:
        raise ReviewError(409, "; ".join(problems))
    rec = db.scalar(select(ReconciliationResult).where(ReconciliationResult.invoice_id == inv.id)
                    .order_by(ReconciliationResult.id.desc()))
    alloc = db.scalar(select(PoAllocation).where(PoAllocation.invoice_id == inv.id))
    billed: dict[int, Decimal] = {}
    for lc in (rec.line_comparisons if rec else []):
        for k, v in (lc.get("billed_qty_by_item") or {}).items():
            billed[int(k)] = billed.get(int(k), Decimal("0")) + Decimal(v)
    return {"codes": codes, "needs_reservation": bool(rec is not None and rec.po_id and (alloc is None or alloc.status not in ("reserved", "committed"))),
            "billed": billed, "po_id": rec.po_id if rec else None,
            "amount": inv.taxable_value if inv.taxable_value is not None else (inv.subtotal or Decimal("0"))}


def _audit_denied(invoice_id: int, user: User, why: str, action: str) -> None:
    with SessionLocal() as db:
        inv = db.get(Invoice, invoice_id)
        audit.record(db, "review_denied", f"{user.username} may not {action} {inv.public_id}: {why}", invoice_id=inv.id,
                     document_id=inv.document_id, actor=user.username, data={"action": action})
        db.commit()


def _release_orphan_reservation(invoice_id: int, note: str) -> None:
    """A reservation made for an approval that then lost the race: release it unless the invoice still
    legitimately holds it (PENDING with matched PO, or APPROVED → committed by the winner)."""
    from app.db.session import write_locked_session
    from app.repositories.allocation_repo import release_for_invoices

    with write_locked_session() as db:
        inv = db.get(Invoice, invoice_id)
        if inv is not None and inv.status in ("REJECTED", "SUPERSEDED"):
            release_for_invoices(db, [invoice_id], note)


def approve(invoice_id: int, user: User, reason: str, expected_codes: list[str] | None = None) -> dict[str, Any]:
    """`expected_codes`: the findings the reviewer saw (the UI sends them). The approval accepts exactly
    those; if anything new is open by the time it is applied, it is refused rather than silently widened."""
    # 1. fast-fail pre-check (read-only — a read session, so it never holds the write lock; repeated under the claim in step 3)
    with ReadSession() as db:
        inv = db.get(Invoice, invoice_id)
        if inv is None:
            raise ReviewError(404, "Invoice not found")
        if inv.status != "PENDING":
            raise ReviewError(409, f"Only PENDING invoices can be approved (this one is {inv.status})")
        try:
            g = _approval_guard(db, inv, user)
        except _Denied as exc:
            db.rollback()
            _audit_denied(invoice_id, user, str(exc), "approve")
            raise
        seen = set(expected_codes) if expected_codes is not None else set(g["codes"])
        unseen = sorted(set(g["codes"]) - seen)
        if unseen:
            raise ReviewError(409, "Open findings differ from what you reviewed — new: " + ", ".join(unseen) + ". Reload and review again.")
        cfg = config_service.snapshot(db)
    # 2. reservation in its own write-locked transaction (never nested inside another lock)
    reserved_now = False
    if g["needs_reservation"]:
        if not g["billed"]:
            raise ReviewError(409, "PO lines are not reliably matched — the PO balance cannot be reserved")
        out = reserve(g["po_id"], invoice_id, g["billed"], g["amount"], Decimal(str(cfg["tolerance.quantity_pct"])),
                      Decimal(str(cfg["tolerance.rounding_abs"])))
        if not out.reserved:
            raise ReviewError(409, f"PO balance could not be reserved: {out.reason}")
        reserved_now = True
    # 3. claim the invoice, re-validate everything on the locked row, apply
    with SessionLocal() as db:
        try:
            inv = _claim(db, invoice_id, "approved", transient="APPROVING")
            g = _approval_guard(db, inv, user)
            unseen = sorted(set(g["codes"]) - seen)
            if unseen:
                raise ReviewError(409, "New findings appeared while you were reviewing: " + ", ".join(unseen)
                                  + ". Reload and review again.")
            if g["needs_reservation"]:
                raise ReviewError(409, "The PO reservation was released while you were reviewing — reload and try again")
        except ReviewError as exc:
            db.rollback()
            if reserved_now:
                _release_orphan_reservation(invoice_id, f"approval by {user.username} did not complete: {exc}")
            if isinstance(exc, _Denied):
                _audit_denied(invoice_id, user, str(exc), "approve")
            raise
        checks, codes = _codes(db, inv)
        hr = _review_row(db, inv, user, "approve", reason, codes, "APPROVED")
        for c in open_findings(checks):
            c.resolved_by = f"review:{hr.id}"
        db.flush()
        overrides = ", ".join(f"{c} ({rule(c).label})" for c in codes) or "none"
        text = (f"Approved by {user.full_name} ({user.username}): {reason}. Findings accepted by the reviewer: {overrides}.\n"
                + explain(db, inv, "APPROVED", latest_checks(db, inv.id), [], []))
        apply_status(db, inv, "APPROVED", codes=[], reason=text, action="Placed in the approved payment queue (approved by "
                     f"{user.username}). No payment is made automatically.", actor=user.username)
        db.commit()
        return {"invoice_id": inv.id, "status": inv.status, "review_id": hr.id, "overridden": codes}


def reject(invoice_id: int, user: User, reason: str) -> dict[str, Any]:
    with SessionLocal() as db:
        inv = _claim(db, invoice_id, "rejected by a reviewer", transient="REJECTING")
        checks, codes = _codes(db, inv)
        hr = _review_row(db, inv, user, "reject", reason, codes, "REJECTED")
        text = f"Rejected by {user.full_name} ({user.username}): {reason}.\n" + explain(db, inv, "REJECTED", checks, open_findings(checks), codes)
        apply_status(db, inv, "REJECTED", codes=codes, reason=text, action=f"Not payable — rejected by {user.username}: {reason}",
                     actor=user.username)
        upsert_draft(db, inv, codes, checks, kind="rejection", note=f"Reason: {reason}", author=user.username)
        db.commit()
        return {"invoice_id": inv.id, "status": inv.status, "review_id": hr.id}


def request_information(invoice_id: int, user: User, message: str) -> dict[str, Any]:
    with SessionLocal() as db:
        inv = _claim(db, invoice_id, "sent an information request")
        checks, codes = _codes(db, inv)
        hr = _review_row(db, inv, user, "request_info", message, codes, "PENDING")
        draft = upsert_draft(db, inv, codes, checks, kind="request", note=message, author=user.username)
        task = db.scalar(select(ReviewTask).where(ReviewTask.invoice_id == inv.id, ReviewTask.status.in_(("open", "in_progress"))))
        if task is not None:
            task.status = "in_progress"
            task.required_actions = list(dict.fromkeys([*(task.required_actions or []), f"Awaiting vendor reply ({utcnow():%d %b %Y})"]))
        audit.record(db, "information_requested", f"{inv.public_id}: {user.username} requested information from the vendor",
                     invoice_id=inv.id, document_id=inv.document_id, actor=user.username,
                     data={"message": message, "communication_id": draft.id if draft else None})
        db.commit()
        return {"invoice_id": inv.id, "status": inv.status, "review_id": hr.id, "communication_id": draft.id if draft else None}


def release_hold(task_id: int, user: User, reason: str) -> dict[str, Any]:
    """Release a payment hold: an APPROVED invoice whose exception-memory basis was revoked afterwards.
    The approval itself is never silently changed; a reviewer with authority over the amount records why
    it may still be paid (e.g. signed amendment received). Not releasing = the invoice stays on hold.
    The task is claimed with a conditional update, so two reviewers cannot both release it."""
    with SessionLocal() as db:
        res = db.execute(update(ReviewTask).where(ReviewTask.id == task_id, ReviewTask.task_type == "MEMORY_REVOKED_AFTER_FINAL",
                                                  ReviewTask.status.in_(("open", "in_progress")))
                         .values(status="resolved", resolved_at=utcnow()))
        if res.rowcount != 1:
            db.rollback()
            t = db.get(ReviewTask, task_id)
            if t is None:
                raise ReviewError(404, "Review task not found")
            if t.task_type != "MEMORY_REVOKED_AFTER_FINAL":
                raise ReviewError(409, "This task is not a payment hold")
            raise ReviewError(409, "This payment hold has already been released — reload")
        t = db.get(ReviewTask, task_id)
        inv = db.get(Invoice, t.invoice_id)
        ok, why = _authorised(user, inv.grand_total)
        if not ok:
            inv_id = inv.id  # read before rollback: touching an expired object would open a new (write-locked) transaction
            db.rollback()
            _audit_denied(inv_id, user, why, "release the payment hold on")
            raise _Denied(403, why)
        hr = HumanReview(review_task_id=t.id, invoice_id=inv.id, reviewer_id=user.id, action="release_hold", reason=reason,
                         field_corrections=[], system_status=inv.status, system_codes=list(t.reason_codes or []),
                         final_status=inv.status)
        db.add(hr)
        db.flush()
        audit.record(db, "payment_hold_released", f"{inv.public_id}: payment hold released by {user.username} — {reason}",
                     invoice_id=inv.id, document_id=inv.document_id, actor=user.username,
                     data={"task_id": t.id, "review_id": hr.id, "reason": reason, "hold_title": t.title})
        still_held = db.scalar(select(ReviewTask.id).where(ReviewTask.invoice_id == inv.id, ReviewTask.id != t.id,
                                                           ReviewTask.task_type == "MEMORY_REVOKED_AFTER_FINAL",
                                                           ReviewTask.status.in_(("open", "in_progress")))) is not None
        db.commit()
        return {"task_id": t.id, "invoice_id": inv.id, "review_id": hr.id, "hold": still_held}


def redecide(invoice_id: int, user: User) -> dict[str, Any]:
    """Re-apply the decision rules to current evidence (PENDING only), under the same claim as reviewer actions."""
    from app.services.decision_engine import decide_and_apply

    with SessionLocal() as db:
        inv = _claim(db, invoice_id, "re-decided")
        d = decide_and_apply(db, inv, config_service.snapshot(db), actor=f"system (requested by {user.username})")
        db.commit()
        return {"invoice_id": inv.id, "status": d.status, "codes": d.codes, "explanation": d.reason}


def correct_fields(invoice_id: int, user: User, corrections: dict[str, str], reason: str) -> dict[str, Any]:
    from app.workflow.orchestrator import reevaluate_invoice

    with SessionLocal() as db:
        # Claimed as PROCESSING in the same transaction as the corrections: nobody can approve on the old
        # evidence while the new run is being built. Any refusal below rolls the claim back.
        inv = _claim(db, invoice_id, "corrected", transient="PROCESSING")
        rec = db.scalar(select(ExtractionResult).where(ExtractionResult.invoice_id == inv.id, ExtractionResult.method == "structuring")
                        .order_by(ExtractionResult.id.desc()))
        if rec is None:
            raise ReviewError(409, "Nothing was extracted from this document (unreadable) — obtain a legible copy and upload it")
        unknown = sorted(set(corrections) - EDITABLE)
        if unknown:
            raise ReviewError(400, f"Fields not editable: {', '.join(unknown)}")
        before_fields = (rec.fields or {}).get("fields", {})
        changes, fixed = [], {}
        for name, raw in corrections.items():
            value, validity, notes, status = _normalise(name, str(raw))
            if status != "found" or value is None or validity < 1.0:
                raise ReviewError(400, f"{FIELD_LABELS.get(name, name)} '{raw}' is not valid: {'; '.join(notes) or status}")
            old = before_fields.get(name, {})
            changes.append({"field": name, "label": FIELD_LABELS.get(name, name), "before": old.get("value"),
                            "before_confidence": old.get("confidence"), "after": value})
            fixed[name] = FieldValue(value=value, raw=str(raw), status="found", confidence=1.0, method=f"reviewer:{user.username}",
                                     evidence=f"Entered by {user.username}: {reason}", verified_by=user.username,
                                     confidence_breakdown={"reviewer": 1.0}, notes=[f"Corrected by {user.username}: {reason}"])
            col = COLUMN.get(name, name)
            if name in ("invoice_date", "due_date"):
                setattr(inv, col, date.fromisoformat(value))
            elif name in ("subtotal", "taxable_value", "discount", "freight", "cgst", "sgst", "igst", "round_off", "grand_total"):
                setattr(inv, col, Decimal(value))
            else:
                setattr(inv, col, value)
            if name == "invoice_number":
                inv.invoice_number_normalized = normalize_invoice_number(value)
        _, codes = _codes(db, inv)
        hr = _review_row(db, inv, user, "correct_fields", reason, codes, None, changes)
        inv.status = "PROCESSING"  # stays claimed until the re-evaluation decides
        audit.record(db, "fields_corrected", f"{inv.public_id}: {user.username} corrected "
                     + ", ".join(f"{c['label']} {c['before']!r} → {c['after']!r}" for c in changes),
                     invoice_id=inv.id, document_id=inv.document_id, actor=user.username, data={"changes": changes, "reason": reason})
        db.commit()
        hr_id = hr.id
    try:
        reevaluate_invoice(invoice_id, actor=user.username, reason=f"fields corrected: {reason}", corrections=fixed)
    except Exception as exc:  # never leave the invoice claimed as PROCESSING
        from app.workflow.orchestrator import _open_error_reviews
        with SessionLocal() as db:
            inv = db.get(Invoice, invoice_id)
            if inv.status == "PROCESSING":
                inv.status, inv.decision_codes = "PENDING", ["PROCESSING_ERROR"]
                inv.status_reason = f"Re-evaluation after correction failed ({type(exc).__name__}); manual review required."
                db.commit()
        _open_error_reviews([invoice_id])
        raise ReviewError(500, f"Corrections saved, but re-evaluation failed: {type(exc).__name__}: {exc}") from exc
    with SessionLocal() as db:
        inv = db.get(Invoice, invoice_id)
        hr = db.get(HumanReview, hr_id)
        hr.final_status = inv.status
        db.commit()
        return {"invoice_id": inv.id, "status": inv.status, "decision_codes": inv.decision_codes, "review_id": hr_id,
                "changes": changes}
