"""Stage 9 — duplicate detection (EC-3).

Explainable rules over several signals, not a single hash:

  CONFIRMED (→ REJECTED, linked to the original):
    same vendor + same invoice number (exact or OCR-equivalent) + same amount
    — or the same file bytes carrying the same invoice number
  PROBABLE (→ PENDING, side-by-side for a human):
    same vendor + same invoice number but a different amount   (altered / revised invoice?)
    same vendor + same amount + dated within 7 days, different number   (re-issued under a new number?)
    same invoice number + same amount, different/unknown vendor identity
    an exact match whose original was REJECTED (a resubmission deserves review, not auto-rejection)

Deliberately NOT a duplicate: same vendor + same amount weeks apart (monthly services, split
deliveries of equal size are normal).

Race safety: non-duplicate invoices claim a unique `payable_key`
(vendor | OCR-canonical invoice no. | fiscal year). Two copies processed concurrently cannot both
claim it — the loser is caught by the database constraint and treated as a confirmed duplicate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.models import DuplicateMatch, Invoice, InvoiceDocument
from app.rules.tax_rules import fiscal_year
from app.services.checks import CheckResult, issue, passed
from app.utils.money import format_inr
from app.utils.normalize import loose_invoice_number, normalize_invoice_number, ocr_canonical
from app.utils.parsing import squash

STAGE = "duplicates"


@dataclass
class DuplicateVerdict:
    classification: str  # none | probable | confirmed
    match: Invoice | None = None
    reason: str = ""
    signals: dict[str, Any] = field(default_factory=dict)
    score: float = 0.0
    compared: int = 0


def _lines_key(inv: Invoice) -> set[tuple]:
    return {(squash(i.description)[:24], str(i.quantity), str(i.unit_price)) for i in inv.items}


def signals(a: Invoice, b: Invoice, sha_a: str | None, sha_b: str | None) -> dict[str, Any]:
    same_vendor = (a.vendor_id is not None and a.vendor_id == b.vendor_id) or \
                  (a.vendor_gstin_extracted is not None and a.vendor_gstin_extracted == b.vendor_gstin_extracted)
    invno_exact = bool(a.invoice_number) and normalize_invoice_number(a.invoice_number) == normalize_invoice_number(b.invoice_number)
    invno_ocr = not invno_exact and bool(a.invoice_number) and ocr_canonical(a.invoice_number) == ocr_canonical(b.invoice_number)
    invno_loose = not (invno_exact or invno_ocr) and bool(a.invoice_number) and loose_invoice_number(a.invoice_number) == loose_invoice_number(b.invoice_number)
    amount_equal = a.grand_total is not None and a.grand_total == b.grand_total
    amount_close = not amount_equal and a.grand_total and b.grand_total and abs(a.grand_total - b.grand_total) <= b.grand_total * Decimal("0.01")
    days = abs((a.invoice_date - b.invoice_date).days) if a.invoice_date and b.invoice_date else None
    la, lb = _lines_key(a), _lines_key(b)
    lines_sim = len(la & lb) / len(la | lb) if la and lb else 0.0
    return {"same_vendor": same_vendor, "invoice_no_exact": invno_exact, "invoice_no_ocr_equivalent": invno_ocr,
            "invoice_no_loose": invno_loose, "amount_equal": amount_equal, "amount_within_1pct": bool(amount_close),
            "days_apart": days, "line_items_similarity": round(lines_sim, 2), "same_file": bool(sha_a) and sha_a == sha_b}


def score(s: dict[str, Any]) -> float:
    v = 0.25 * s["same_vendor"] + (0.35 if s["invoice_no_exact"] or s["invoice_no_ocr_equivalent"] else 0.15 if s["invoice_no_loose"] else 0)
    v += 0.2 if s["amount_equal"] else 0.1 if s["amount_within_1pct"] else 0
    v += 0.1 if s["days_apart"] == 0 else 0.05 if (s["days_apart"] is not None and s["days_apart"] <= 7) else 0
    v += 0.1 * s["line_items_similarity"] + (0.2 if s["same_file"] else 0)
    return round(min(v, 1.0), 3)


def classify(s: dict[str, Any], original_status: str, threshold: float) -> tuple[str, str]:
    num_match = s["invoice_no_exact"] or s["invoice_no_ocr_equivalent"]
    num_how = "same invoice number" if s["invoice_no_exact"] else "same invoice number (allowing for OCR misreads)"
    within_week = s["days_apart"] is not None and s["days_apart"] <= 7
    if (s["same_vendor"] and num_match and s["amount_equal"]) or (s["same_file"] and num_match):
        if original_status == "REJECTED":
            return "probable", f"same vendor, {num_how} and amount as an invoice that was previously REJECTED — resubmission needs review"
        return "confirmed", f"same vendor, {num_how} and same amount" + (" (identical file)" if s["same_file"] else "")
    if s["same_vendor"] and num_match:
        return "probable", f"same vendor and {num_how} but a different amount — altered or revised invoice?"
    if s["same_vendor"] and s["amount_equal"] and within_week:
        return "probable", (f"same vendor, same amount, {s['days_apart']} day(s) apart"
                            + (", identical line items" if s["line_items_similarity"] >= 0.9 else "") + ", different invoice number — re-issued?")
    if num_match and s["amount_equal"]:
        return "probable", f"{num_how} and amount, but vendor identity differs or is unverified"
    if score(s) >= threshold:
        return "probable", f"similarity score {score(s):.2f} ≥ {threshold:.2f}"
    return "none", ""


def detect(db: Session, inv: Invoice, *, lookback_days: int, threshold: float) -> DuplicateVerdict:
    since = utcnow() - timedelta(days=lookback_days)
    conds = []
    if inv.vendor_id is not None:
        conds.append(Invoice.vendor_id == inv.vendor_id)
    if inv.vendor_gstin_extracted:
        conds.append(Invoice.vendor_gstin_extracted == inv.vendor_gstin_extracted)
    if inv.invoice_number_normalized:
        conds.append(Invoice.invoice_number_normalized == inv.invoice_number_normalized)
    if not conds:
        return DuplicateVerdict("none")
    # Confirmed duplicates are excluded as comparison targets: the original is the payable record, and
    # comparing against a copy rejected *as a duplicate of this very invoice* would flag the original
    # (e.g. after re-processing) as a "resubmission of a rejected invoice".
    candidates = db.scalars(select(Invoice).where(Invoice.id != inv.id, Invoice.status != "SUPERSEDED",
                                                  Invoice.duplicate_of_id.is_(None),
                                                  Invoice.created_at >= since, or_(*conds))).all()
    sha_of = {d.id: d.sha256 for d in db.scalars(select(InvoiceDocument).where(
        InvoiceDocument.id.in_({c.document_id for c in candidates} | {inv.document_id})))}
    best = DuplicateVerdict("none", compared=len(candidates))
    rank = {"none": 0, "probable": 1, "confirmed": 2}
    for c in candidates:
        s = signals(inv, c, sha_of.get(inv.document_id), sha_of.get(c.document_id))
        cls, reason = classify(s, c.status, threshold)
        sc = score(s)
        if (rank[cls], sc) > (rank[best.classification], best.score):
            best = DuplicateVerdict(cls, c, reason, s, sc, len(candidates))
    return best


def payable_key(inv: Invoice) -> str | None:
    if inv.vendor_id is None or not inv.invoice_number or inv.invoice_date is None:
        return None
    return f"{inv.vendor_id}|{ocr_canonical(inv.invoice_number)}|{fiscal_year(inv.invoice_date)}"


def claim_payable_key(db: Session, inv: Invoice) -> Invoice | None:
    """Claim this invoice's payable key. Returns the invoice already holding it, if any (race-safe)."""
    key = payable_key(inv)
    if key is None:
        return None
    holder = db.scalar(select(Invoice).where(Invoice.payable_key == key, Invoice.id != inv.id))
    if holder is not None:
        return holder
    try:
        with db.begin_nested():
            inv.payable_key = key
            db.flush()
    except IntegrityError:
        inv.payable_key = None
        return db.scalar(select(Invoice).where(Invoice.payable_key == key))
    return None


def check_duplicates(db: Session, inv: Invoice, *, lookback_days: int, threshold: float) -> tuple[list[CheckResult], DuplicateVerdict]:
    verdict = detect(db, inv, lookback_days=lookback_days, threshold=threshold)
    if verdict.classification == "none":
        holder = claim_payable_key(db, inv)
        if holder is not None:  # lost a race with a concurrent copy
            verdict = DuplicateVerdict("confirmed", holder, "same vendor, invoice number and fiscal year already claimed by a "
                                       "concurrently processed invoice", {"payable_key_conflict": True}, 1.0, verdict.compared)
    if verdict.classification == "none":
        return [passed(STAGE, "DUPLICATE_CHECK", f"No duplicate among {verdict.compared} related invoice(s) in the last {lookback_days} days",
                       evidence={"compared": verdict.compared, "payable_key": inv.payable_key})], verdict
    m = verdict.match
    db.add(DuplicateMatch(invoice_id=inv.id, matched_invoice_id=m.id, classification=verdict.classification, score=verdict.score,
                          signals=verdict.signals))
    desc = (f"{m.public_id} ({m.invoice_number or 'no number'}, {format_inr(m.grand_total)}, "
            f"{m.invoice_date.strftime('%d %b %Y') if m.invoice_date else 'no date'}, status {m.status})")
    ev = {"matched_invoice_id": m.id, "matched_public_id": m.public_id, "score": verdict.score, "signals": verdict.signals}
    if verdict.classification == "confirmed":
        inv.duplicate_of_id = m.id
        return [issue(STAGE, "DUPLICATE_CHECK", "fail", "DUPLICATE_CONFIRMED", "critical",
                      f"Confirmed duplicate of {desc}: {verdict.reason}", evidence={**ev, "definitive": True})], verdict
    # A probable duplicate with its own invoice number still claims its own key; one that shares the
    # original's key (same number, different amount) must not — the original keeps it until a human decides.
    if payable_key(inv) != m.payable_key:
        claim_payable_key(db, inv)
    return [issue(STAGE, "DUPLICATE_CHECK", "warn", "DUPLICATE_PROBABLE", "high",
                  f"Possible duplicate of {desc}: {verdict.reason}", evidence=ev)], verdict
