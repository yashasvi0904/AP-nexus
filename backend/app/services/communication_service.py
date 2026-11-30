"""Vendor communication drafts — built only from verified invoice facts, never sent automatically.

A draft is created/updated when an invoice needs something from the vendor (PENDING with
vendor-actionable findings) or is rejected. A human must edit/approve it; the prototype has no email
integration, so "approved" means "ready to send".
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Invoice, InvoiceCheck, Vendor, VendorCommunication
from app.rules.approval_rules import rule
from app.utils.money import format_inr

SIGNATURE = "Regards,\nAccounts Payable\nNexus Retail Pvt Ltd\nap@nexusretail.example"
DRAFT_NOTE = "[Draft generated from verified invoice data — review and edit before sending. Not sent automatically.]"


def _facts(db: Session, inv: Invoice, checks: list[InvoiceCheck]) -> dict:
    missing = sorted({(c.evidence or {}).get("label") for c in checks
                      if c.finding_code in ("MISSING_CRITICAL_FIELDS", "UNREADABLE_FIELDS") and (c.evidence or {}).get("label")})
    return {"invoice_number": inv.invoice_number or "(no invoice number)", "po_number": inv.po_number or "(no PO quoted)",
            "invoice_date": inv.invoice_date.strftime("%d %b %Y") if inv.invoice_date else "(no date)",
            "amount": format_inr(inv.grand_total) if inv.grand_total is not None else "(amount not read)",
            "fields": ", ".join(missing) if missing else "the mandatory details"}


def upsert_draft(db: Session, inv: Invoice, codes: list[str], checks: list[InvoiceCheck], *, kind: str,
                 note: str | None = None, author: str = "system") -> VendorCommunication | None:
    """kind: 'request' (PENDING — ask the vendor) or 'rejection' (REJECTED — inform the vendor).

    Keeps drafts truthful across re-decisions:
      * reviewer messages (request-information notes) are kept and re-included every time;
      * once a human edits the subject/body, the wording is theirs — it is never regenerated; if the
        findings change afterwards the draft is flagged `outdated` for them to look at;
      * a system-written draft that no longer has anything to ask is discarded (not left stale);
      * a rejection supersedes any open request draft.
    """
    facts = _facts(db, inv, checks)
    open_drafts = db.scalars(select(VendorCommunication).where(VendorCommunication.invoice_id == inv.id,
                                                               VendorCommunication.status == "draft")
                             .order_by(VendorCommunication.id)).all()
    draft = next((d for d in open_drafts if (d.facts or {}).get("kind", "request") == kind), None)
    for d in open_drafts:
        if d is not draft and kind == "rejection":
            _discard(d, "superseded: the invoice was rejected")
    old = dict(draft.facts or {}) if draft is not None else {}
    notes = list(old.get("notes") or [])
    if note and note not in notes:
        notes.append(note)
    asks = []
    for code in codes:
        ask = rule(code).vendor_ask
        if ask:
            text = ask.format(**facts)
            if text not in asks:
                asks.append(text)
    vendor_codes = sorted(c for c in codes if rule(c).vendor_ask)
    if draft is not None and old.get("edited_by"):
        if note:  # add the new message to the human's wording rather than rewriting it
            add = f"Additionally: {note}"
            draft.body = (draft.body.replace(SIGNATURE, f"{add}\n\n{SIGNATURE}", 1) if SIGNATURE in (draft.body or "")
                          else f"{draft.body}\n\n{add}")
        changed = vendor_codes != sorted(old.get("vendor_codes") or [])
        draft.facts = {**old, "notes": notes, "current_codes": codes,
                       "outdated": bool(old.get("outdated") or changed),
                       **({"outdated_reason": f"findings changed after {old['edited_by']} edited this draft"} if changed else {})}
        return draft
    asks += notes
    if not asks:
        if draft is not None:
            _discard(draft, "no longer needed: nothing to ask the vendor after re-evaluation")
        return None
    vendor = db.get(Vendor, inv.vendor_id) if inv.vendor_id else None
    greeting = f"Dear {vendor.legal_name} accounts team," if vendor else "Dear Sir/Madam,"
    ref = (f"We received your invoice {facts['invoice_number']} dated {facts['invoice_date']} for {facts['amount']} "
           f"(PO {facts['po_number']}).")
    if kind == "rejection":
        subject = f"Invoice {facts['invoice_number']}: not accepted for payment"
        lead = "We are unable to accept it for payment:"
        close = "Please contact us if you believe this is in error."
    else:
        subject = f"Invoice {facts['invoice_number']}: information needed before payment"
        lead = "Before we can process it for payment, we need the following:"
        close = "Please reply to this email with the requested details or documents."
    body = "\n\n".join([greeting, ref, lead + "\n" + "\n".join(f"  • {a}" for a in asks), close, SIGNATURE, DRAFT_NOTE])
    template = f"{kind}:{'+'.join(vendor_codes)}" if vendor_codes else kind
    if draft is None:
        draft = VendorCommunication(invoice_id=inv.id, document_id=inv.document_id, vendor_id=inv.vendor_id, created_by=author)
        db.add(draft)
    recipient = draft.recipient if old.get("recipient_set_by") else (vendor.email if vendor else draft.recipient)
    draft.template, draft.recipient, draft.subject, draft.body = template[:40], recipient, subject, body
    draft.facts = {**{k: v for k, v in old.items() if k in ("recipient_set_by",)}, **facts, "codes": codes,
                   "vendor_codes": vendor_codes, "notes": notes, "kind": kind}
    return draft


def _discard(d: VendorCommunication, reason: str) -> None:
    d.status = "discarded"
    d.facts = {**(d.facts or {}), "discarded_reason": reason}


def discard_open_drafts(db: Session, inv: Invoice, reason: str) -> int:
    rows = db.scalars(select(VendorCommunication).where(VendorCommunication.invoice_id == inv.id,
                                                        VendorCommunication.status == "draft")).all()
    for r in rows:
        _discard(r, reason)
    return len(rows)
