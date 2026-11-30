"""Stage 12 — exception intelligence: reuse past human resolutions, narrowly and visibly (EC-6).

A past resolution resolves a new discrepancy only if EVERY guardrail holds:
  * the finding type is memory-eligible (configured) and is not a hard control (never configurable)
  * the invoice has no open critical finding (e.g. blocked vendor, invalid/inactive GST registration)
  * record is active (not revoked) and explicitly marked reusable
  * same vendor, same product (PO item code; else same HSN + near-identical description), same currency
  * the invoice date lies inside the record's validity window (a missing end date = open-ended)
  * the invoice's effective unit price ≤ the approved ceiling; and the PO restriction, if any, matches
  * the record's optional quantity / price-variance caps are not exceeded (checked again under a lock)
  * memory.auto_apply is on (otherwise the match is only *suggested* to the reviewer)

Uses are recorded in a ledger (exception_memory_usages); counts and caps come from ACTIVE ledger rows.
Revoking a record re-opens the findings it resolved on non-final invoices and flags final ones for
remediation. The original finding is never erased: it is marked `resolved_by = "memory:<id>"`.
"""
from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.db.session import write_locked_session
from app.models import ExceptionMemory, ExceptionMemoryUsage, Invoice, InvoiceCheck, PoItem, ReviewTask, User
from app.repositories.memory_usage_repo import cap_problems, claim, refresh_counter, totals
from app.services import audit
from app.services.checks import SEVERITY_RANK, CheckResult
from app.services.config_service import NEVER_MEMORY_ELIGIBLE
from app.utils.money import format_inr, q2
from app.utils.parsing import squash

STAGE = "exceptions"
FINAL_STATUSES = ("APPROVED", "REJECTED")
Z = Decimal("0")

GUARDRAILS = [
    "Only configured, memory-eligible discrepancy types (implemented: PRICE_VARIANCE). Duplicates, vendor and GST failures, "
    "quantities above PO/GRN, overbilling and arithmetic errors can never be resolved by memory, whatever the configuration.",
    "Never applied when the invoice has an open critical finding (e.g. blocked vendor, inactive GST registration).",
    "Record must be active (not revoked) and explicitly marked reusable — one-off approvals are never reused.",
    "Same vendor and same product (PO item code; or same HSN with a near-identical description) — never a similar product.",
    "Same currency; invoice date inside the record's validity window — expired approvals are never reused.",
    "Invoice unit price (after line discounts) must not exceed the approved ceiling; PO-restricted approvals stay on that PO.",
    "Optional quantity and price-variance caps are enforced across all invoices, atomically; an exhausted record is not reused.",
    "Creating a reusable record requires authority for its maximum potential exposure (approval limit ≥ exposure; uncapped "
    "records only by an administrator).",
    "Revoking a record re-opens the findings it resolved on invoices without a final decision; final invoices are flagged "
    "for remediation, never silently changed.",
    "Every use is recorded on the invoice, in the usage ledger and in the audit trail; the original finding is kept.",
    "Memory never lifts the auto-approval limit or any mandatory human approval (enforced by the decision engine).",
]


def label(m: ExceptionMemory | int) -> str:
    return f"EXM-{(m if isinstance(m, int) else m.id):04d}"


@dataclass
class CandidateEval:
    memory_id: int
    label: str
    eligible: bool
    reasons: list[str]
    summary: str

    def as_dict(self) -> dict:
        return {"memory_id": self.memory_id, "label": self.label, "eligible": self.eligible, "reasons": self.reasons,
                "summary": self.summary}


@dataclass
class MemoryVerdict:
    finding: str
    item: PoItem | None
    invoice_price: Decimal | None
    chosen: ExceptionMemory | None = None
    applied: bool = False
    note: str = ""
    candidates: list[CandidateEval] = field(default_factory=list)


def _same_product(m: ExceptionMemory, item: PoItem) -> tuple[bool, str]:
    if m.item_code:
        return (m.item_code == item.item_code,
                f"different product ({m.item_code} vs {item.item_code or 'no item code'})")
    sim = difflib.SequenceMatcher(None, squash(m.item_description), squash(item.description)).ratio()
    return (m.hsn_sac == item.hsn_sac and sim >= 0.9, f"different product (HSN {m.hsn_sac} vs {item.hsn_sac}, similarity {sim:.2f})")


def _ceiling(m: ExceptionMemory) -> Decimal:
    return Decimal(str((m.scope or {}).get("max_unit_price") or (m.approved_values or {}).get("unit_price") or "0"))


def _use_size(check: CheckResult) -> tuple[Decimal, Decimal]:
    """(quantity, price-variance value) this finding would consume from a record's caps."""
    qty = Decimal(str((check.evidence or {}).get("quantity") or "0"))
    price = Decimal(str(check.actual)) if check.actual is not None else Z
    po_price = Decimal(str(check.expected)) if check.expected is not None else price
    return qty, q2(max(price - po_price, Z) * qty)


def evaluate(db: Session, inv: Invoice, check: CheckResult, *, blocking: list[str], auto_apply: bool) -> MemoryVerdict:
    po_item_ids = (check.evidence or {}).get("po_item_ids") or []
    price = Decimal(str(check.actual)) if check.actual is not None else None
    if len(po_item_ids) != 1 or price is None:
        return MemoryVerdict(check.finding, None, price, note="memory covers single-item price variances only")
    item = db.get(PoItem, po_item_ids[0])
    po = item.po
    on = inv.invoice_date or date.today()
    currency = inv.currency or po.currency
    qty, variance = _use_size(check)
    records = db.scalars(select(ExceptionMemory).where(ExceptionMemory.exception_type == check.finding,
                                                       ExceptionMemory.vendor_id == inv.vendor_id)
                         .order_by(ExceptionMemory.approved_at.desc())).all()
    verdict = MemoryVerdict(check.finding, item, price)
    for m in records:
        reasons: list[str] = []
        if m.status != "active":
            reasons.append(f"{m.status}" + (f" on {m.revoked_at:%d %b %Y} by {m.revoked_by}: {m.revoke_reason}" if m.revoked_at else ""))
        if not m.reusable:
            reasons.append("one-off approval (not marked reusable)")
        if m.resolution != "APPROVE":
            reasons.append(f"past resolution was {m.resolution}, not an approval")
        ok, why = _same_product(m, item)
        if not ok:
            reasons.append(why)
        if m.currency != currency:
            reasons.append(f"different currency ({m.currency} vs {currency})")
        if on < m.valid_from:
            reasons.append(f"not valid until {m.valid_from:%d %b %Y}")
        if m.valid_to and on > m.valid_to:
            reasons.append(f"expired on {m.valid_to:%d %b %Y}")
        ceiling = _ceiling(m)
        if price > ceiling:
            reasons.append(f"invoice price {format_inr(price)} exceeds the approved ceiling {format_inr(ceiling)}")
        po_only = (m.scope or {}).get("po_number_only")
        if po_only and po_only != po.po_number:
            reasons.append(f"approval limited to {po_only}")
        if ok and not reasons:
            reasons += cap_problems(m, totals(db, m.id, exclude_invoice_id=inv.id), qty, variance)
        period = f"valid {m.valid_from:%d %b %Y}–{m.valid_to:%d %b %Y}" if m.valid_to else f"valid from {m.valid_from:%d %b %Y} (open-ended)"
        summary = (f"{label(m)}: {m.item_code or m.item_description} up to {format_inr(ceiling)}, "
                   f"{m.contract_reference or 'no contract ref'}, approved by {m.reviewer} on {m.approved_at:%d %b %Y}, {period}")
        verdict.candidates.append(CandidateEval(m.id, label(m), not reasons, reasons, summary))
    eligible = [c for c in verdict.candidates if c.eligible]
    if not eligible:
        verdict.note = ("no past resolution for this vendor and discrepancy type" if not verdict.candidates else
                        "past resolutions found but none may be reused: "
                        + "; ".join(f"{c.label} — {', '.join(c.reasons)}" for c in verdict.candidates[:3]))
        return verdict
    verdict.chosen = next(m for m in records if m.id == eligible[0].memory_id)  # most recent eligible
    if blocking:
        verdict.note = (f"{label(verdict.chosen)} would match, but memory is never applied while a critical finding is "
                        f"open ({', '.join(blocking)})")
    elif not auto_apply:
        verdict.note = f"{label(verdict.chosen)} matches — suggested only (automatic reuse is switched off)"
    else:
        verdict.applied = True
        verdict.note = f"resolved by {label(verdict.chosen)}"
    return verdict


def run_for_invoice(db: Session, inv: Invoice, checks: list[CheckResult], *, eligible_types: list[str],
                    auto_apply: bool) -> tuple[list[CheckResult], list[MemoryVerdict]]:
    """Evaluate every open, eligible finding; apply where allowed (claiming the use atomically)."""
    eligible_types = [t for t in eligible_types if t not in NEVER_MEMORY_ELIGIBLE]
    open_findings = [c for c in checks if c.finding and c.result != "pass" and not c.resolved_by]
    targets = [c for c in open_findings if c.finding in eligible_types]
    blocking = sorted({c.finding for c in open_findings if SEVERITY_RANK.get(c.severity, 0) >= SEVERITY_RANK["critical"]})
    out: list[CheckResult] = []
    verdicts: list[MemoryVerdict] = []
    for c in targets:
        v = evaluate(db, inv, c, blocking=blocking, auto_apply=auto_apply)
        if v.applied:
            qty, _ = _use_size(c)
            db.commit()  # the ledger claim runs in its own write-locked transaction
            outcome = claim(v.chosen.id, inv.id, c.row_id, v.item.id, qty, Decimal(str(c.actual)), Decimal(str(c.expected)))
            if not outcome.ok:  # revoked or cap reached between evaluation and claim
                v.applied, v.note = False, f"{label(v.chosen)} could not be applied: {outcome.reason}"
        verdicts.append(v)
        item_txt = f"{v.item.item_code or v.item.description[:30]} @ {format_inr(v.invoice_price)}" if v.item else c.finding
        ev = {"resolves_check_id": c.row_id, "finding": c.finding, "candidates": [x.as_dict() for x in v.candidates],
              "applied": v.applied, "memory_id": v.chosen.id if v.chosen else None,
              "memory_label": label(v.chosen) if v.chosen else None, "guardrails": GUARDRAILS}
        if v.applied:
            m = db.get(ExceptionMemory, v.chosen.id)
            c.resolved_by = f"memory:{m.id}"
            if c.row_id is not None:
                db.get(InvoiceCheck, c.row_id).resolved_by = c.resolved_by
            ev.update(contract_reference=m.contract_reference, approved_by=m.reviewer, reason=m.reason)
            validity = f", valid to {m.valid_to:%d %b %Y}" if m.valid_to else ", open-ended"
            out.append(CheckResult(STAGE, "EXCEPTION_MEMORY", "pass",
                                   f"{c.finding} on {item_txt} resolved by {label(m)}: {m.reason} (approved by {m.reviewer} on "
                                   f"{m.approved_at:%d %b %Y}, {m.contract_reference or 'no contract ref'}{validity})",
                                   evidence=ev))
            audit.record(db, "memory_applied", f"{inv.public_id}: {c.finding} resolved by {label(m)} ({m.contract_reference})",
                         invoice_id=inv.id, document_id=inv.document_id, job_id=inv.job_id, stage=STAGE,
                         data={"memory_id": m.id, "check_id": c.row_id})
        else:
            out.append(CheckResult(STAGE, "EXCEPTION_MEMORY", "uncertain",
                                   f"{c.finding} on {item_txt} not resolved by memory: {v.note} — needs human review",
                                   severity="info", evidence=ev))
    return out, verdicts


def resolution_problems(db: Session, invoice_id: int) -> list[str]:
    """Decision-time guard (called by the decision engine before any approval): every finding resolved by
    memory must still be backed by an ACTIVE record and an ACTIVE usage. Reads current state, so a
    revocation made a moment before the decision is honoured."""
    from sqlalchemy import func as _f

    run = db.scalar(select(_f.max(InvoiceCheck.run_no)).where(InvoiceCheck.invoice_id == invoice_id)) or 1
    problems = []
    for chk in db.scalars(select(InvoiceCheck).where(InvoiceCheck.invoice_id == invoice_id, InvoiceCheck.run_no == run,
                                                     InvoiceCheck.resolved_by.like("memory:%"))):
        mid = int(chk.resolved_by.split(":")[1])
        m = db.get(ExceptionMemory, mid)
        use = db.scalar(select(ExceptionMemoryUsage).where(ExceptionMemoryUsage.memory_id == mid,
                                                           ExceptionMemoryUsage.invoice_id == invoice_id,
                                                           ExceptionMemoryUsage.status == "active"))
        if m is None or m.status != "active":
            problems.append(f"{chk.finding_code} was resolved by {label(mid)}, which is no longer active")
        elif use is None:
            problems.append(f"{chk.finding_code} was resolved by {label(mid)} but that use is no longer active in the ledger")
    return problems


# ---------------------------------------------------------------------------- reviewer feedback → memory
class MemoryRuleError(ValueError):
    pass


class MemoryAuthorityError(PermissionError):
    pass


def periods_overlap(a_start: date, a_end: date | None, b_start: date, b_end: date | None) -> bool:
    """Closed intervals; a missing end date is an unbounded future."""
    return a_start <= (b_end or date.max) and b_start <= (a_end or date.max)


def find_overlap(db: Session, *, vendor_id: int, item_code: str | None, currency: str, start: date, end: date | None,
                 exclude_id: int | None = None) -> ExceptionMemory | None:
    rows = db.scalars(select(ExceptionMemory).where(
        ExceptionMemory.exception_type == "PRICE_VARIANCE", ExceptionMemory.vendor_id == vendor_id,
        ExceptionMemory.item_code == item_code, ExceptionMemory.currency == currency,
        ExceptionMemory.status == "active", ExceptionMemory.reusable.is_(True))).all()
    return next((r for r in rows if r.id != exclude_id and periods_overlap(r.valid_from, r.valid_to, start, end)), None)


def potential_exposure(ceiling: Decimal, po_price: Decimal, max_quantity: Decimal | None,
                       max_variance_value: Decimal | None) -> Decimal | None:
    """Most a reusable price approval can ever cost above PO prices; None = unbounded (no cap)."""
    bounds = []
    if max_variance_value is not None:
        bounds.append(max_variance_value)
    if max_quantity is not None:
        bounds.append(q2(max(ceiling - po_price, Z) * max_quantity))
    return min(bounds) if bounds else None


def check_authority(user: User, *, reusable: bool, exposure: Decimal | None) -> tuple[bool, str]:
    if not reusable:
        return True, "one-off record: no future exposure"
    if user.role == "admin":
        return True, "administrator"
    if exposure is None:
        return False, ("an uncapped reusable approval has unlimited exposure — set a quantity or value cap within your "
                       "approval limit, or ask an administrator")
    if user.approval_limit is None or user.approval_limit < exposure:
        return False, (f"maximum potential exposure {format_inr(exposure)} exceeds your approval limit "
                       f"{format_inr(user.approval_limit) if user.approval_limit is not None else '(none)'}")
    return True, f"exposure {format_inr(exposure)} within approval limit {format_inr(user.approval_limit)}"


def create_from_review(db: Session, *, invoice_id: int, check_id: int, user: User, reason: str,
                       contract_reference: str | None, reusable: bool, valid_from: date | None, valid_to: date | None,
                       max_unit_price: Decimal | None, restrict_to_po: bool, default_validity_days: int,
                       open_ended: bool = False, max_quantity: Decimal | None = None,
                       max_variance_value: Decimal | None = None) -> ExceptionMemory:
    """Store a reviewer's resolution of a PRICE_VARIANCE as narrowly scoped memory."""
    inv = db.get(Invoice, invoice_id)
    chk = db.get(InvoiceCheck, check_id)
    if inv is None or chk is None or chk.invoice_id != invoice_id:
        raise MemoryRuleError("Invoice or check not found")
    if chk.finding_code != "PRICE_VARIANCE":
        raise MemoryRuleError(f"Only PRICE_VARIANCE findings can be stored as memory (this check is {chk.finding_code})")
    if inv.vendor_id is None:
        raise MemoryRuleError("Invoice has no verified vendor — memory cannot be scoped")
    ids = (chk.evidence or {}).get("po_item_ids") or []
    if len(ids) != 1:
        raise MemoryRuleError("Memory can only be created for a single-item price variance")
    item = db.get(PoItem, ids[0])
    invoice_price = q2(Decimal(str(chk.actual)))  # stored business values are in paise (effective prices are 4 dp internally)
    ceiling = q2(max_unit_price) if max_unit_price is not None else invoice_price
    if ceiling > invoice_price:
        raise MemoryRuleError(f"Ceiling {format_inr(ceiling)} may not exceed the price actually reviewed ({format_inr(invoice_price)})")
    if (max_quantity is not None and max_quantity <= 0) or (max_variance_value is not None and max_variance_value <= 0):
        raise MemoryRuleError("Caps must be positive")
    start = valid_from or inv.invoice_date or date.today()
    if open_ended:
        if user.role != "admin":
            raise MemoryRuleError("Only an administrator may create an open-ended (no end date) record")
        end = None
    else:
        end = valid_to or start + timedelta(days=default_validity_days)
        if end < start:
            raise MemoryRuleError("valid_to is before valid_from")
        if (end - start).days > 730:
            raise MemoryRuleError("Validity may not exceed 2 years — re-confirm long-running price agreements")
    exposure = potential_exposure(ceiling, item.unit_price, max_quantity, max_variance_value)
    ok, why = check_authority(user, reusable=reusable, exposure=exposure)
    if not ok:
        audit.record(db, "memory_create_denied", f"{user.username} may not create a reusable approval for {item.item_code}: {why}",
                     invoice_id=inv.id, document_id=inv.document_id, actor=user.username,
                     data={"exposure": str(exposure) if exposure is not None else "unbounded",
                           "approval_limit": str(user.approval_limit) if user.approval_limit is not None else None})
        db.commit()  # the denial itself is audited
        raise MemoryAuthorityError(why)
    currency = inv.currency or item.po.currency
    if reusable:
        clash = find_overlap(db, vendor_id=inv.vendor_id, item_code=item.item_code, currency=currency, start=start, end=end)
        if clash is not None:
            raise MemoryRuleError(f"{label(clash)} already covers this vendor and item for an overlapping period — revoke it first")
    m = ExceptionMemory(
        exception_type="PRICE_VARIANCE", vendor_id=inv.vendor_id, item_code=item.item_code, item_description=item.description,
        hsn_sac=item.hsn_sac, po_number=item.po.po_number, source_invoice_ref=inv.invoice_number, currency=currency,
        original_values={"po_unit_price": str(item.unit_price), "invoice_unit_price": str(invoice_price),
                         "variance_pct": (chk.evidence or {}).get("variance_pct")},
        approved_values={"unit_price": str(ceiling)}, resolution="APPROVE", reason=reason, contract_reference=contract_reference,
        reviewer=user.username, approved_at=utcnow(), valid_from=start, valid_to=end, reusable=reusable,
        scope={"max_unit_price": str(ceiling), **({"po_number_only": item.po.po_number} if restrict_to_po else {"any_po_of_vendor": True})},
        max_quantity=max_quantity, max_variance_value=max_variance_value, status="active", origin="review")
    db.add(m)
    db.flush()
    period = f"valid {start:%d %b %Y}–{end:%d %b %Y}" if end else f"valid from {start:%d %b %Y}, open-ended"
    audit.record(db, "memory_created", f"{label(m)} created by {user.username} from {inv.public_id}: {item.item_code} up to "
                 f"{format_inr(ceiling)}, {'reusable' if reusable else 'one-off'}, {period}",
                 invoice_id=inv.id, document_id=inv.document_id, actor=user.username,
                 data={"memory_id": m.id, "check_id": check_id, "authority": why,
                       "exposure": str(exposure) if exposure is not None else "unbounded"})
    return m


def revoke(memory_id: int, *, actor: str, reason: str) -> dict:
    """Revoke a record and undo its effect where it is still safe to do so.

    Runs in its own write-locked transaction and locks the memory record FIRST — the same lock and the
    same order as `memory_usage_repo.claim()`. So either a claim commits first (and its usage is seen and
    handled here) or this revocation commits first (and the claim finds the record revoked). No active
    usage can remain against a revoked record."""
    with write_locked_session() as db:
        return _revoke_locked(db, memory_id, actor=actor, reason=reason)


def _revoke_locked(db: Session, memory_id: int, *, actor: str, reason: str) -> dict:
    m = db.scalar(select(ExceptionMemory).where(ExceptionMemory.id == memory_id).with_for_update())
    if m is None:
        raise MemoryRuleError("Memory record not found")
    if m.status == "revoked":
        raise MemoryRuleError(f"{label(m)} is already revoked")
    now = utcnow()
    m.status, m.revoked_at, m.revoked_by, m.revoke_reason = "revoked", now, actor, reason
    reopened, flagged = [], []
    for u in db.scalars(select(ExceptionMemoryUsage).where(ExceptionMemoryUsage.memory_id == memory_id,
                                                           ExceptionMemoryUsage.status == "active")).all():
        inv = db.get(Invoice, u.invoice_id)
        if inv.status in FINAL_STATUSES:
            # Never silently change a final decision: flag it for audit and manual remediation.
            u.status, u.note = "final_flagged", f"record revoked after the invoice was {inv.status}: {reason}"
            db.add(ReviewTask(invoice_id=inv.id, task_type="MEMORY_REVOKED_AFTER_FINAL", priority="high", status="open",
                              title=f"{label(m)} revoked after {inv.public_id} was {inv.status}",
                              description=f"{inv.public_id} was {inv.status} with a finding resolved by {label(m)}, which "
                                          f"{actor} revoked on {now:%d %b %Y}: {reason}. Review whether remediation is needed.",
                              required_actions=["Review the original decision", "Record remediation (e.g. recovery from vendor)"],
                              reason_codes=["MEMORY_REVOKED_AFTER_FINAL"]))
            flagged.append(inv.public_id)
            continue
        u.status, u.note = "invalidated", f"record revoked: {reason}"
        chk = db.get(InvoiceCheck, u.check_id) if u.check_id else None
        finding = chk.finding_code if chk else "PRICE_VARIANCE"
        if chk is not None and chk.resolved_by == f"memory:{m.id}":
            chk.resolved_by = None  # re-open the original finding (its evidence is unchanged)
        db.add(InvoiceCheck(invoice_id=inv.id, run_no=1, stage=STAGE, check_code="EXCEPTION_MEMORY_REVOKED", result="uncertain",
                            severity="high", finding_code=None,
                            message=f"{label(m)} was revoked by {actor} on {now:%d %b %Y} ({reason}); {finding} is open again",
                            evidence={"memory_id": m.id, "reopened_check_id": u.check_id, "reason": reason}))
        old_status = inv.status
        inv.pipeline = [dict(s, status="warning", summary=f"{label(m)} revoked — {finding} re-opened")
                        if s["key"] == STAGE else s for s in inv.pipeline]
        db.flush()
        # The decision engine re-decides from the re-opened evidence: PENDING, review task, vendor draft.
        from app.services import config_service
        from app.services.decision_engine import decide_and_apply

        decide_and_apply(db, inv, config_service.snapshot(db), actor=actor)
        inv.status_reason = f"{label(m)} was revoked ({reason}); the {finding} it had resolved is open again and needs human review."
        audit.record(db, "status_changed", f"{inv.public_id}: {old_status} → {inv.status} ({label(m)} revoked; {finding} re-opened)",
                     invoice_id=inv.id, document_id=inv.document_id, actor=actor, data={"memory_id": m.id})
        reopened.append(inv.public_id)
    db.flush()
    refresh_counter(db, m.id)
    audit.record(db, "memory_revoked", f"{label(m)} revoked by {actor}: {reason}" +
                 (f"; re-opened {', '.join(reopened)}" if reopened else "") +
                 (f"; flagged final {', '.join(flagged)}" if flagged else ""),
                 actor=actor, data={"memory_id": m.id, "reason": reason, "revoked_at": now.isoformat(),
                                    "reopened_invoices": reopened, "flagged_final_invoices": flagged})
    return {"memory_id": m.id, "label": label(m), "reopened_invoices": reopened, "flagged_final_invoices": flagged}
