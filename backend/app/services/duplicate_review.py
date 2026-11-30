"""Reviewer resolution of a PROBABLE duplicate (policy agreed before Phase 5).

While unresolved, a probable duplicate is PENDING and holds NO PO balance (its PO match is evaluated
but not reserved). When a reviewer confirms it is not a duplicate, the PO allocation is attempted
transactionally (same write-locked path as the pipeline). The invoice stays PENDING either way:
approval is the decision engine's job (Phase 6), not this action's.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select, update

from app.db.base import utcnow
from app.db.session import SessionLocal
from app.models import DuplicateMatch, HumanReview, Invoice, InvoiceCheck, ReconciliationResult, User
from app.repositories.allocation_repo import reserve
from app.services import audit, config_service
from app.services.decision_engine import decide_and_apply, latest_checks, latest_run, open_findings
from app.utils.money import format_inr


class DuplicateReviewError(ValueError):
    pass


def _lock_pending(db, invoice_id: int) -> bool:
    """First statement of the transaction: a no-op conditional UPDATE that takes the write/row lock and
    proves the invoice is still PENDING (same claim pattern as the reviewer actions)."""
    return db.execute(update(Invoice).where(Invoice.id == invoice_id, Invoice.status == "PENDING")
                      .values(status="PENDING")).rowcount == 1


def confirm_not_duplicate(invoice_id: int, reviewer: User, reason: str) -> dict:
    with SessionLocal() as db:
        locked = _lock_pending(db, invoice_id)
        inv = db.get(Invoice, invoice_id)
        if inv is None:
            raise DuplicateReviewError("Invoice not found")
        if not locked or "DUPLICATE_PROBABLE" not in (inv.decision_codes or []):
            raise DuplicateReviewError("Only a PENDING invoice with an unresolved probable duplicate can be cleared")
        match = db.scalar(select(DuplicateMatch).where(DuplicateMatch.invoice_id == invoice_id, DuplicateMatch.classification == "probable"))
        other = db.get(Invoice, match.matched_invoice_id).public_id if match else "the earlier invoice"
        rec = db.scalar(select(ReconciliationResult).where(ReconciliationResult.invoice_id == invoice_id)
                        .order_by(ReconciliationResult.id.desc()))
        cfg = config_service.snapshot(db)
        run = latest_run(db, inv.id)
        db.add(InvoiceCheck(invoice_id=inv.id, run_no=run, stage="duplicates", check_code="DUPLICATE_REVIEW", finding_code=None,
                            result="pass", severity="info",
                            message=f"{reviewer.username} confirmed this is not a duplicate of {other}: {reason}",
                            evidence={"reviewer": reviewer.username, "reason": reason, "matched_public_id": other}))
        audit.record(db, "duplicate_cleared", f"{inv.public_id}: probable duplicate of {other} cleared by {reviewer.username} — {reason}",
                     invoice_id=inv.id, document_id=inv.document_id, actor=reviewer.username)
        po_id = rec.po_id if rec else None
        billed: dict[int, Decimal] = {}
        for lc in (rec.line_comparisons if rec else []):
            for k, v in (lc.get("billed_qty_by_item") or {}).items():
                billed[int(k)] = billed.get(int(k), Decimal("0")) + Decimal(v)
        unreliable = rec is None or any(lc.get("match") in ("unmatched", "ambiguous") for lc in rec.line_comparisons)
        amount = inv.taxable_value if inv.taxable_value is not None else (inv.subtotal or Decimal("0"))
        db.commit()

    if po_id is None or not billed or unreliable:
        outcome = {"reserved": False, "reason": "no reliable PO match to reserve against — PO matching needs review"}
    else:
        a = reserve(po_id, invoice_id, billed, amount, Decimal(str(cfg["tolerance.quantity_pct"])),
                    Decimal(str(cfg["tolerance.rounding_abs"])), commit=True)
        outcome = {"reserved": a.reserved, "remaining_after": str(a.remaining_after), "excess": str(a.excess_value),
                   "reason": a.reason, "allocation_id": a.allocation_id}

    with SessionLocal() as db:
        if not _lock_pending(db, invoice_id):  # rejected / re-processed meanwhile: undo our reservation, stop
            db.rollback()
            if outcome["reserved"]:
                from app.services.review_service import _release_orphan_reservation
                _release_orphan_reservation(invoice_id, f"duplicate review by {reviewer.username} did not complete")
            raise DuplicateReviewError("The invoice changed while the duplicate review was in progress — reload and try again")
        inv = db.get(Invoice, invoice_id)
        checks = latest_checks(db, inv.id)
        hr = HumanReview(invoice_id=inv.id, reviewer_id=reviewer.id, action="confirm_not_duplicate", reason=reason,
                         system_status=inv.status, system_codes=list(inv.decision_codes or []), final_status=None)
        db.add(hr)
        db.flush()
        for c in open_findings(checks):
            if c.finding_code == "DUPLICATE_PROBABLE" or (c.finding_code == "RESERVATION_DEFERRED" and outcome["reserved"]):
                c.resolved_by = f"review:{hr.id}"
        if outcome["reserved"]:
            msg = f"PO balance reserved after duplicate review; {format_inr(Decimal(outcome['remaining_after']))} remains on the PO"
            db.add(InvoiceCheck(invoice_id=inv.id, run_no=run, stage="po_match", check_code="PO_BALANCE", result="pass",
                                severity="info", message=msg, evidence=outcome))
        else:
            msg = f"PO balance could NOT be reserved after duplicate review: {outcome['reason']}"
            over = Decimal(outcome.get("excess") or "0") > 0
            already = any(c.finding_code == "PO_OVERBILLED" for c in open_findings(checks))
            if not already:
                db.add(InvoiceCheck(invoice_id=inv.id, run_no=run, stage="po_match", check_code="PO_BALANCE", result="fail",
                                    finding_code="PO_OVERBILLED" if over else "PO_BALANCE_NOT_EVALUATED",
                                    severity="high", message=msg, evidence=outcome))
        db.flush()
        # The decision engine decides from the updated evidence (it may approve if nothing else is open).
        d = decide_and_apply(db, inv, config_service.snapshot(db), actor="system")
        hr.final_status = inv.status
        audit.record(db, "duplicate_review_decided", f"{inv.public_id}: after duplicate review by {reviewer.username} → "
                     f"{inv.status}; {msg}", invoice_id=inv.id, document_id=inv.document_id, actor=reviewer.username, data=outcome)
        db.commit()
        return {"invoice_id": invoice_id, "status": inv.status, "decision_codes": inv.decision_codes, "allocation": outcome,
                "review_id": hr.id}
