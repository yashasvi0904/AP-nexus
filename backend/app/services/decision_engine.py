"""Stage 13 — the decision engine: evidence in, APPROVED / PENDING / REJECTED out.

Deterministic. It reads the latest run's check rows (the evidence), adds decision-time policy checks,
and applies the approval rules (rules/approval_rules.py):

  * REJECTED  — any open finding that is a definitive failure under explicit policy
  * PENDING   — any other open finding (or an early stop: unreadable, incomplete, probable duplicate)
  * APPROVED  — nothing open: every check passed or was resolved (by exception memory or a reviewer)

Decision-time policy checks (recomputed on every decision, stored as evidence):
  * every memory-based resolution is still backed by an active record and use (revocation guard)
  * grand total within the auto-approval limit (otherwise a reviewer with enough authority must approve)
  * a matched PO must actually hold a reservation for this invoice

`apply_status()` is the single place where a status takes effect, for the system and for reviewers:
APPROVED commits the PO reservation and enters the payment queue; REJECTED releases the reservation,
the exception-memory uses and the duplicate-detection key; PENDING keeps an open review task and a
vendor draft when the vendor has to act. Explanations are assembled from recorded evidence only.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.models import (Invoice, InvoiceCheck, PoAllocation, PurchaseOrder, ReconciliationResult, ReviewTask, User, Vendor)
from app.repositories.memory_usage_repo import release_for_invoices as release_memory_uses
from app.rules.approval_rules import OVERRIDABLE, REJECT, SEVERITY_ORDER, is_reject, rule
from app.services import audit
from app.services.communication_service import discard_open_drafts, upsert_draft
from app.services.exception_memory import resolution_problems
from app.utils.money import format_inr

FINAL = ("APPROVED", "REJECTED")
POLICY_STAGE = "decision"
# Every invoice-level stage that must have actually run before anything can be approved (fail closed).
REQUIRED_STAGES = ("completeness", "vendor", "tax", "arithmetic", "duplicates", "po_match", "grn_match", "exceptions")


def pipeline_gaps(inv: Invoice) -> tuple[list[str], list[str]]:
    """(stages that never ran, stages that crashed) according to the invoice's own pipeline record."""
    by_key = {s.get("key"): s for s in inv.pipeline or []}
    not_run = [k for k in REQUIRED_STAGES if (by_key.get(k) or {}).get("status") not in ("passed", "warning", "failed")]
    crashed = [k for k in REQUIRED_STAGES
               if (by_key.get(k) or {}).get("status") == "failed" and str((by_key.get(k) or {}).get("summary") or "").startswith("Internal error")]
    return not_run, crashed


# ---------------------------------------------------------------------------- evidence access
def latest_run(db: Session, invoice_id: int) -> int:
    return db.scalar(select(func.max(InvoiceCheck.run_no)).where(InvoiceCheck.invoice_id == invoice_id)) or 1


def latest_checks(db: Session, invoice_id: int) -> list[InvoiceCheck]:
    run = latest_run(db, invoice_id)
    return list(db.scalars(select(InvoiceCheck).where(InvoiceCheck.invoice_id == invoice_id, InvoiceCheck.run_no == run)
                           .order_by(InvoiceCheck.id)))


def open_findings(checks: list[InvoiceCheck]) -> list[InvoiceCheck]:
    return [c for c in checks if c.finding_code and c.result != "pass" and not c.resolved_by]


def _definitive_reject(c: InvoiceCheck, overbilling_action: str) -> bool:
    if c.finding_code == "GSTIN_INVALID":
        return bool((c.evidence or {}).get("definitive"))  # read from a text layer → what the vendor printed
    return is_reject(c.finding_code, overbilling_action=overbilling_action)


# ---------------------------------------------------------------------------- policy checks
def _policy_checks(db: Session, inv: Invoice, cfg: dict, run: int, existing: list[InvoiceCheck]) -> None:
    """Recompute decision-time policy checks for this run (derived rows; reviewer-resolved ones are kept)."""
    kept = {c.check_code for c in existing if c.stage == POLICY_STAGE and c.resolved_by}
    db.execute(delete(InvoiceCheck).where(InvoiceCheck.invoice_id == inv.id, InvoiceCheck.run_no == run,
                                          InvoiceCheck.stage == POLICY_STAGE, InvoiceCheck.resolved_by.is_(None)))

    def add(code, result, message, finding=None, severity="info", evidence=None):
        if code in kept:
            return
        db.add(InvoiceCheck(invoice_id=inv.id, run_no=run, stage=POLICY_STAGE, check_code=code, finding_code=finding,
                            result=result, severity=severity, message=message, evidence=evidence))

    problems = resolution_problems(db, inv.id)
    if problems:
        add("MEMORY_RESOLUTIONS", "fail", "; ".join(problems), "MEMORY_RESOLUTION_INVALID", "high", {"problems": problems})
    elif any((c.resolved_by or "").startswith("memory:") for c in existing):
        add("MEMORY_RESOLUTIONS", "pass", "Every memory-based resolution is still backed by an active record")
    limit = Decimal(str(cfg["approval.auto_approve_limit"]))
    if inv.grand_total is not None and inv.grand_total > limit:
        add("AUTO_APPROVAL_LIMIT", "warn", f"Grand total {format_inr(inv.grand_total)} exceeds the auto-approval limit "
            f"{format_inr(limit)} — a reviewer with sufficient authority must approve", "ABOVE_AUTO_APPROVAL_LIMIT", "high",
            {"limit": str(limit), "amount": str(inv.grand_total)})
    elif inv.grand_total is not None:
        add("AUTO_APPROVAL_LIMIT", "pass", f"Grand total {format_inr(inv.grand_total)} within the auto-approval limit {format_inr(limit)}")
    rec = db.scalar(select(ReconciliationResult).where(ReconciliationResult.invoice_id == inv.id)
                    .order_by(ReconciliationResult.id.desc()))
    alloc = db.scalar(select(PoAllocation).where(PoAllocation.invoice_id == inv.id))
    po_findings_open = any(c.stage == "po_match" and c.finding_code and c.result != "pass" and not c.resolved_by for c in existing)
    if rec is not None and rec.po_id and not po_findings_open:
        if alloc is None or alloc.status not in ("reserved", "committed"):
            add("PO_RESERVATION", "fail", "The PO matched but no balance is reserved for this invoice",
                "PO_RESERVATION_MISSING", "high")
        else:
            add("PO_RESERVATION", "pass", f"PO balance {alloc.status} for this invoice ({format_inr(alloc.amount)})")
    db.flush()


# ---------------------------------------------------------------------------- decision
@dataclass
class Decision:
    status: str
    codes: list[str]
    reason: str
    action: str
    report: dict[str, Any] = field(default_factory=dict)


def decide(db: Session, inv: Invoice, cfg: dict) -> Decision:
    """Compute the outcome from current evidence (does not apply it)."""
    run = latest_run(db, inv.id)
    reached_matching = db.scalar(select(ReconciliationResult.id).where(ReconciliationResult.invoice_id == inv.id)) is not None
    # Fail closed: a crash is never "no findings", and approval needs evidence from every stage.
    not_run, crashed = pipeline_gaps(inv)
    errored = bool(crashed) or "PROCESSING_ERROR" in (inv.decision_codes or [])
    if inv.status not in FINAL and reached_matching and not errored:  # policy checks on partial evidence would mislead
        _policy_checks(db, inv, cfg, run, latest_checks(db, inv.id))
    checks = latest_checks(db, inv.id)
    open_ = open_findings(checks)
    codes = {c.finding_code for c in open_} | ({*inv.decision_codes} if not reached_matching else set())
    if errored:
        codes.add("PROCESSING_ERROR")
    codes = sorted(codes)
    rejects = sorted({c.finding_code for c in open_ if _definitive_reject(c, str(cfg["po.overbilling_action"]))})
    if inv.status == "REJECTED" or rejects:
        status = "REJECTED"
        codes = rejects or codes
    elif codes:
        status = "PENDING"
    elif not_run:
        status, codes = "PENDING", ["PIPELINE_INCOMPLETE"]
    else:
        status = "APPROVED"
    reason = explain(db, inv, status, checks, open_, codes)
    if status == "APPROVED":
        action = "Placed in the approved payment queue" + (f" (due {inv.due_date:%d %b %Y})" if inv.due_date else "") + \
                 ". No payment is made automatically."
    else:
        # Name the specific fields for data findings (from the completeness evidence rows)
        field_labels: dict[str, list[str]] = {}
        for c in open_:
            label = (c.evidence or {}).get("label") if c.stage == "completeness" else None
            if label:
                field_labels.setdefault(c.finding_code, []).append(label)
        acts = []
        for c in codes:
            for a in rule(c).actions:
                if c in field_labels:
                    a = f"{a} — {', '.join(field_labels[c])}"
                if a not in acts:
                    acts.append(a)
        action = "; ".join(acts) if acts else "Review manually"
        hint = next((c for c in checks if c.check_code == "VENDOR_SUGGESTION"), None)
        if hint is not None:  # carry the reviewer hint (never used for verification) into the action
            ev = hint.evidence or {}
            action += (f"; Probable vendor (unverified): {ev.get('vendor_code')} {ev.get('legal_name')} — confirm the GSTIN "
                       "against the original")
    return Decision(status, codes, reason, action)


def explain(db: Session, inv: Invoice, status: str, checks: list[InvoiceCheck], open_: list[InvoiceCheck], codes: list[str]) -> str:
    """Grounded explanation: every sentence comes from a recorded check or stage summary."""
    head = {"APPROVED": "Approved", "PENDING": "Needs review", "REJECTED": "Rejected"}[status]
    vendor = db.get(Vendor, inv.vendor_id) if inv.vendor_id else None
    who = f"{vendor.vendor_code} {vendor.legal_name}" if vendor else (inv.vendor_name_extracted or "unidentified vendor")
    amount = format_inr(inv.grand_total) if inv.grand_total is not None else "amount not read"
    lines = [f"{head}: invoice {inv.invoice_number or '(no number)'} from {who}, {amount}."]
    passed = sum(1 for c in checks if c.result == "pass")
    if open_:
        lines.append(f"{len(open_)} open finding(s) out of {len(checks)} checks:")
        for c in sorted(open_, key=lambda c: -SEVERITY_ORDER.get(c.severity, 0)):
            cat = rule(c.finding_code).category
            tag = {"reject": "definitive", "blocking": "must be resolved", "overridable": "reviewer may approve with reason"}[cat]
            lines.append(f"  • [{c.finding_code} — {tag}] {c.message}")
    elif codes == ["PIPELINE_INCOMPLETE"]:
        lines.append("Not approved because not every check ran: " + ", ".join(pipeline_gaps(inv)[0]))
    elif "PROCESSING_ERROR" in codes:
        crashed = pipeline_gaps(inv)[1]
        lines.append("Automatic processing failed" + (f" at stage '{crashed[0]}'" if crashed else "")
                     + " — the checks after it did not run; manual review required.")
    elif codes:
        lines.append("Stopped before validation: " + ", ".join(codes) + (f" — {inv.status_reason}" if inv.status_reason else ""))
    resolved = [c for c in checks if c.resolved_by]
    if not open_ and not codes:
        lines.append(f"{passed} of {len(checks)} checks passed" + (f"; {len(resolved)} finding(s) resolved:" if resolved else "."))
    for c in resolved:
        kind, _, ref = c.resolved_by.partition(":")
        by = f"exception memory EXM-{int(ref):04d}" if kind == "memory" else f"reviewer decision #{ref}"
        lines.append(f"  • {c.finding_code} resolved by {by}: {c.message}")
    for st in inv.pipeline or []:
        if st.get("status") in ("passed", "warning") and st.get("key") not in ("decision",) and st.get("summary"):
            mark = "✓" if st["status"] == "passed" else "⚠"
            lines.append(f"  {mark} {st['label']}: {st['summary']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------- applying an outcome
def suggest_assignee(db: Session, amount: Decimal | None) -> str | None:
    reviewers = db.scalars(select(User).where(User.role == "reviewer", User.is_active.is_(True))).all()
    able = sorted((u for u in reviewers if u.approval_limit is not None and (amount is None or u.approval_limit >= amount)),
                  key=lambda u: u.approval_limit)
    if able:
        return able[0].username
    admin = db.scalar(select(User).where(User.role == "admin"))
    return admin.username if admin else None


def _ensure_task(db: Session, inv: Invoice, codes: list[str], checks: list[InvoiceCheck], reason: str) -> ReviewTask:
    task = db.scalar(select(ReviewTask).where(ReviewTask.invoice_id == inv.id, ReviewTask.status.in_(("open", "in_progress")),
                                              ReviewTask.task_type != "MEMORY_REVOKED_AFTER_FINAL"))
    sev = max((SEVERITY_ORDER.get(c.severity, 0) for c in open_findings(checks)), default=3)
    primary = max(codes, key=lambda c: (rule(c).category == REJECT, rule(c).category != OVERRIDABLE), default="REVIEW")
    actions = []
    for c in codes:
        actions += [a for a in rule(c).actions if a not in actions]
    if task is None:
        task = ReviewTask(invoice_id=inv.id, document_id=inv.document_id, status="open")
        db.add(task)
    task.task_type = primary
    task.title = f"{inv.public_id}: {rule(primary).label}" + (f" (+{len(codes) - 1} more)" if len(codes) > 1 else "")
    task.description = reason
    task.required_actions = actions
    task.reason_codes = codes
    task.priority = "high" if sev >= 3 or (inv.grand_total or 0) > Decimal("200000") else "medium"
    task.assigned_to = task.assigned_to or suggest_assignee(db, inv.grand_total)
    inv.assigned_reviewer = task.assigned_to
    return task


def _close_tasks(db: Session, inv: Invoice) -> None:
    for t in db.scalars(select(ReviewTask).where(ReviewTask.invoice_id == inv.id, ReviewTask.status.in_(("open", "in_progress")),
                                                 ReviewTask.task_type != "MEMORY_REVOKED_AFTER_FINAL")):
        t.status, t.resolved_at = "resolved", utcnow()


def build_report(db: Session, inv: Invoice, status: str, codes: list[str], reason: str, action: str, actor: str) -> dict:
    checks = latest_checks(db, inv.id)
    rec = db.scalar(select(ReconciliationResult).where(ReconciliationResult.invoice_id == inv.id)
                    .order_by(ReconciliationResult.id.desc()))
    po = db.get(PurchaseOrder, rec.po_id) if rec and rec.po_id else None
    alloc = db.scalar(select(PoAllocation).where(PoAllocation.invoice_id == inv.id))
    vendor = db.get(Vendor, inv.vendor_id) if inv.vendor_id else None
    task = db.scalar(select(ReviewTask).where(ReviewTask.invoice_id == inv.id).order_by(ReviewTask.id.desc()))

    def row(c):
        return {"id": c.id, "stage": c.stage, "check": c.check_code, "finding": c.finding_code, "result": c.result,
                "severity": c.severity, "message": c.message, "resolved_by": c.resolved_by,
                "category": rule(c.finding_code).category if c.finding_code else None}
    return {
        "status": status, "decided_by": actor, "decided_at": utcnow().isoformat(timespec="seconds"), "run_no": latest_run(db, inv.id),
        "explanation": reason, "recommended_action": action, "open_codes": codes,
        "summary": {"checks": len(checks), "passed": sum(c.result == "pass" for c in checks),
                    "failed": sum(c.result == "fail" for c in checks), "warnings": sum(c.result == "warn" for c in checks),
                    "uncertain": sum(c.result == "uncertain" for c in checks), "resolved": sum(bool(c.resolved_by) for c in checks)},
        "validations": {"passed": [row(c) for c in checks if c.result == "pass"],
                        "failed": [row(c) for c in checks if c.result == "fail"],
                        "uncertain": [row(c) for c in checks if c.result in ("warn", "uncertain")]},
        "matched": {"vendor": {"id": vendor.id, "code": vendor.vendor_code, "name": vendor.legal_name} if vendor else None,
                    "po": po.po_number if po else None, "grn_ids": rec.grn_ids if rec else [],
                    "allocation": {"status": alloc.status, "amount": str(alloc.amount)} if alloc else None},
        "memory_used": [c.resolved_by for c in checks if (c.resolved_by or "").startswith("memory:")],
        "review_task_id": task.id if task and task.status in ("open", "in_progress") else None,
        "extraction_confidence": inv.extraction_confidence,
    }


def apply_status(db: Session, inv: Invoice, status: str, *, codes: list[str], reason: str, action: str, actor: str) -> None:
    """The only place an outcome takes effect (system decisions and reviewer actions alike)."""
    old = inv.status
    checks = latest_checks(db, inv.id)
    alloc = db.scalar(select(PoAllocation).where(PoAllocation.invoice_id == inv.id))
    if status == "APPROVED":
        if alloc is not None and alloc.status == "reserved":
            alloc.status, alloc.note = "committed", f"committed on approval by {actor}"
        _close_tasks(db, inv)
        discard_open_drafts(db, inv, "invoice approved")
    elif status == "REJECTED":
        if alloc is not None and alloc.status == "reserved":
            alloc.status, alloc.note = "released", f"released on rejection by {actor}"
        inv.payable_key = None  # a corrected resubmission must not be blocked as a duplicate of a rejected invoice
        release_memory_uses(db, [inv.id], "released", f"invoice rejected by {actor}")
        _close_tasks(db, inv)
        upsert_draft(db, inv, codes, checks, kind="rejection", author=actor)
    else:
        _ensure_task(db, inv, codes, checks, reason)
        upsert_draft(db, inv, codes, checks, kind="request", author=actor)
    inv.status, inv.decision_codes = status, codes
    inv.status_reason, inv.explanation, inv.recommended_action = reason.split("\n")[0], reason, action
    inv.decided_at, inv.decided_by = utcnow(), actor
    db.flush()
    inv.decision_report = build_report(db, inv, status, codes, reason, action, actor)
    audit.record(db, "decision_made", f"{inv.public_id}: {old} → {status}" + (f" [{', '.join(codes)}]" if codes else "")
                 + f" by {actor}", invoice_id=inv.id, document_id=inv.document_id, job_id=inv.job_id, actor=actor,
                 stage="decision", data={"from": old, "to": status, "codes": codes, "action": action})


def decide_and_apply(db: Session, inv: Invoice, cfg: dict, actor: str = "system") -> Decision:
    d = decide(db, inv, cfg)
    apply_status(db, inv, d.status, codes=d.codes, reason=d.reason, action=d.action, actor=actor)
    return d
