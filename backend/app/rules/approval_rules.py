"""Approval policy as data: what each finding means for the decision.

  REJECT       — definitive failure under explicit policy → the system REJECTS (only on confirmed evidence)
  BLOCKING     — a reviewer cannot approve while it is open; the data, document, PO or GRN must change first
  OVERRIDABLE  — a reviewer may approve with a written reason (their judgement is recorded)

Any code not listed is treated as BLOCKING (safe default). Vendor templates describe what to ask the
vendor for; they are filled only with verified facts by the communication service.
"""
from __future__ import annotations

from dataclasses import dataclass, field

REJECT, BLOCKING, OVERRIDABLE = "reject", "blocking", "overridable"


@dataclass(frozen=True)
class Rule:
    category: str
    label: str
    actions: tuple[str, ...] = ()
    vendor_ask: str | None = None  # what the vendor must do (None = internal issue)


RULES: dict[str, Rule] = {
    # --- definitive rejections ------------------------------------------------------------------------
    "DUPLICATE_CONFIRMED": Rule(REJECT, "Confirmed duplicate", ("No payment — the original is the payable record",),
                                "This invoice duplicates one already received; no payment will be made against this copy."),
    "VENDOR_BLOCKED": Rule(REJECT, "Vendor blocked", ("Do not pay; route to vendor management",),
                           "Your vendor account is blocked in our system; we cannot process invoices until re-onboarding is complete."),
    "GST_REGISTRATION_INACTIVE": Rule(REJECT, "GST registration not active", ("Do not pay; tax credit would be lost",),
                                      "Your GST registration is not active; please share an active registration or a corrected invoice."),
    "PO_CANCELLED": Rule(REJECT, "PO cancelled", ("Do not pay against a cancelled PO",),
                         "The purchase order quoted on the invoice has been cancelled."),
    # --- blocking (needs a change before anyone can approve) ----------------------------------------------
    "UNREADABLE_DOCUMENT": Rule(BLOCKING, "Document unreadable", ("Obtain a legible copy and re-process",),
                                "The invoice copy we received cannot be read; please send a clear, legible copy (original PDF preferred)."),
    "MISSING_CRITICAL_FIELDS": Rule(BLOCKING, "Critical fields missing", ("Obtain the missing details, then correct fields",),
                                    "The invoice is missing mandatory details ({fields}); please send a corrected invoice."),
    "UNREADABLE_FIELDS": Rule(BLOCKING, "Fields unreadable", ("Verify against the original and correct fields",),
                              "Some details on the invoice ({fields}) are not legible; please send a clearer copy."),
    "LOW_CONFIDENCE": Rule(BLOCKING, "Low-confidence extraction", ("Verify the flagged values against the original (correct fields)",)),
    "PROCESSING_ERROR": Rule(BLOCKING, "Processing error", ("Re-process the document or review manually",)),
    "PIPELINE_INCOMPLETE": Rule(BLOCKING, "Not every check ran", ("Re-process the document so every check runs",)),
    "DUPLICATE_PROBABLE": Rule(BLOCKING, "Possible duplicate", ("Compare with the earlier invoice; confirm not-a-duplicate or reject",),
                               "Please confirm whether invoice {invoice_number} is a re-issue of an invoice already sent."),
    "PO_OVERBILLED": Rule(BLOCKING, "Billing exceeds the PO", ("Ask for a credit note or a PO amendment; do not pay the excess",),
                          "Invoice {invoice_number} takes billing on {po_number} beyond the ordered value; please issue a credit note for the excess or confirm a PO amendment."),
    "QTY_OVER_PO": Rule(BLOCKING, "Quantity exceeds the PO", ("Credit note or PO amendment needed",),
                        "The quantity billed exceeds the quantity ordered on {po_number}."),
    "QTY_OVER_RECEIVED": Rule(BLOCKING, "Billed more than received", ("Hold until the goods receipt is recorded",),
                              "We have not yet received all goods billed on invoice {invoice_number}; payment will follow receipt, or please bill only what was delivered."),
    "GRN_NOT_FOUND": Rule(BLOCKING, "No goods receipt", ("Wait for / record the goods receipt",)),
    "PO_NOT_FOUND": Rule(BLOCKING, "PO not found", ("Confirm the correct PO with the vendor/requester",),
                         "The PO reference on invoice {invoice_number} does not match our records; please confirm the correct PO number."),
    "PO_REFERENCE_MISSING": Rule(BLOCKING, "No PO reference", ("Obtain the PO reference",),
                                 "Invoice {invoice_number} does not quote a purchase order; please confirm the PO number."),
    "PO_AMBIGUOUS": Rule(BLOCKING, "PO ambiguous", ("Confirm which PO applies",),
                         "Please confirm which purchase order invoice {invoice_number} relates to."),
    "PO_VENDOR_MISMATCH": Rule(BLOCKING, "PO belongs to another vendor", ("Confirm the PO reference",),
                               "The PO quoted on invoice {invoice_number} is not issued to you; please confirm the PO number."),
    "PO_CLOSED": Rule(BLOCKING, "PO closed", ("Confirm with procurement before any payment",)),
    "PO_CURRENCY_MISMATCH": Rule(BLOCKING, "Currency differs from PO", ("Obtain a corrected invoice",)),
    "CURRENCY_UNSUPPORTED": Rule(BLOCKING, "Currency not approved for vendor", ("Obtain a corrected invoice",)),
    "BILLED_TO_WRONG_ENTITY": Rule(BLOCKING, "Billed to another entity", ("Obtain an invoice addressed to our GSTIN",),
                                   "Invoice {invoice_number} is addressed to a different GSTIN; please re-issue it to our GSTIN."),
    "VENDOR_UNKNOWN": Rule(BLOCKING, "Vendor not in master", ("Route to vendor onboarding",)),
    "VENDOR_INACTIVE": Rule(BLOCKING, "Vendor inactive", ("Confirm with vendor management",)),
    "VENDOR_NAME_GSTIN_CONFLICT": Rule(BLOCKING, "Name/GSTIN conflict", ("Verify vendor identity independently (possible fraud)",)),
    "GSTIN_INVALID": Rule(BLOCKING, "GSTIN invalid", ("Obtain a corrected invoice",),
                          "The GSTIN printed on invoice {invoice_number} is not valid; please send a corrected invoice."),
    "GSTIN_POSSIBLE_MISREAD": Rule(BLOCKING, "GSTIN possibly misread", ("Verify the GSTIN against the original (correct fields)",)),
    "VENDOR_GSTIN_OCR_MATCH": Rule(BLOCKING, "GSTIN read approximately", ("Verify the GSTIN against the original (correct fields)",)),
    "TAX_TYPE_MISMATCH": Rule(BLOCKING, "Wrong GST type", ("Obtain a corrected tax invoice",),
                              "Invoice {invoice_number} charges the wrong type of GST for this supply; please issue a corrected tax invoice (or a credit note and re-invoice)."),
    "TAX_AMOUNT_MISMATCH": Rule(BLOCKING, "GST amount wrong", ("Obtain a corrected tax invoice",),
                                "The GST amount on invoice {invoice_number} does not match the applicable rate; please send a corrected invoice."),
    "GST_RATE_MISMATCH": Rule(BLOCKING, "GST rate wrong", ("Obtain a corrected tax invoice",),
                              "A GST rate on invoice {invoice_number} differs from the applicable rate; please send a corrected invoice."),
    "CGST_SGST_UNEQUAL": Rule(BLOCKING, "CGST ≠ SGST", ("Obtain a corrected tax invoice",)),
    "LINE_ARITHMETIC_MISMATCH": Rule(BLOCKING, "Line arithmetic wrong", ("Obtain a corrected invoice",),
                                     "The line amounts on invoice {invoice_number} do not add up; please send a corrected invoice."),
    "SUBTOTAL_MISMATCH": Rule(BLOCKING, "Subtotal wrong", ("Obtain a corrected invoice",)),
    "TOTAL_MISMATCH": Rule(BLOCKING, "Total wrong", ("Obtain a corrected invoice",),
                           "The total on invoice {invoice_number} does not add up; please send a corrected invoice."),
    "INVOICE_LINE_NOT_ON_PO": Rule(BLOCKING, "Line not on the PO", ("Confirm with the requester; obtain a PO amendment",)),
    "LINE_MATCH_AMBIGUOUS": Rule(BLOCKING, "Line matching ambiguous", ("Confirm the line mapping manually",)),
    "BUNDLE_MAPPING_AMBIGUOUS": Rule(BLOCKING, "Bundle mapping ambiguous", ("Confirm the bundle components manually",)),
    "PO_BALANCE_NOT_EVALUATED": Rule(BLOCKING, "PO balance not evaluated", ("Resolve the line matching first",)),
    "LINES_NOT_AVAILABLE": Rule(BLOCKING, "No line items", ("Verify the lines against the original",)),
    "RESERVATION_DEFERRED": Rule(BLOCKING, "PO balance not reserved", ("Resolve the duplicate question first",)),
    "MEMORY_RESOLUTION_INVALID": Rule(BLOCKING, "Memory resolution no longer valid", ("Review the re-opened discrepancy",)),
    "PO_RESERVATION_MISSING": Rule(BLOCKING, "PO balance not reserved", ("Re-run matching or review the PO",)),
    "TAX_SUPPLY_TYPE_UNKNOWN": Rule(BLOCKING, "Supply type unknown", ("Verify vendor state / place of supply",)),
    "PRICE_NOT_VERIFIABLE": Rule(BLOCKING, "Price not verifiable", ("Verify unit prices manually",)),
    "LINE_VALUES_INCOMPLETE": Rule(BLOCKING, "Line values incomplete", ("Verify the lines against the original",)),
    "TOTAL_NOT_VERIFIABLE": Rule(BLOCKING, "Total not verifiable", ("Verify the totals against the original",)),
    # --- overridable with a written reason ------------------------------------------------------------------
    "PRICE_VARIANCE": Rule(OVERRIDABLE, "Price above PO", ("Approve with reason (e.g. contract amendment) or ask for a credit note",),
                           "The unit price on invoice {invoice_number} is above the agreed PO price; please share the supporting contract amendment or a credit note."),
    "BUNDLE_PRICE_MISMATCH": Rule(OVERRIDABLE, "Bundle price differs", ("Approve with reason or ask for a credit note",)),
    "BUNDLE_REVIEW_REQUIRED": Rule(OVERRIDABLE, "Bundle mapping needs confirmation", ("Confirm the mapping",)),
    "ABOVE_AUTO_APPROVAL_LIMIT": Rule(OVERRIDABLE, "Above auto-approval limit", ("Approval by a reviewer with sufficient authority",)),
    "PO_REFERENCE_IMPLIED": Rule(OVERRIDABLE, "PO implied, not quoted", ("Confirm the implied PO",)),
    "VENDOR_NAME_MISMATCH": Rule(OVERRIDABLE, "Vendor name differs", ("Confirm vendor identity",)),
    "CURRENCY_NOT_STATED": Rule(OVERRIDABLE, "Currency not stated", ("Confirm currency",)),
    "BUYER_GSTIN_MISSING": Rule(OVERRIDABLE, "Buyer GSTIN missing", ("Confirm the invoice is addressed to us",)),
    "GST_VERIFICATION_UNAVAILABLE": Rule(OVERRIDABLE, "GST status unverified", ("Verify registration on the GST portal",)),
    "HSN_UNKNOWN": Rule(OVERRIDABLE, "HSN/SAC not in reference", ("Verify the rate manually",)),
    "HSN_MISSING": Rule(OVERRIDABLE, "HSN/SAC missing", ("Verify the rate manually",)),
    "HSN_INVALID_FORMAT": Rule(OVERRIDABLE, "HSN/SAC malformed", ("Verify the rate manually",)),
    "TAX_NOT_VERIFIABLE": Rule(OVERRIDABLE, "Tax not verifiable", ("Verify the tax manually",)),
    "NO_TAX_CHARGED": Rule(OVERRIDABLE, "No GST charged", ("Confirm the supply is exempt",)),
    "ROUND_OFF_EXCESSIVE": Rule(OVERRIDABLE, "Large round-off", ("Confirm the round-off",)),
}

SEVERITY_ORDER = {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 0}


def rule(code: str) -> Rule:
    return RULES.get(code, Rule(BLOCKING, code.replace("_", " ").capitalize(), ("Review manually",)))


def is_reject(code: str, *, overbilling_action: str = "pending") -> bool:
    return rule(code).category == REJECT or (code == "PO_OVERBILLED" and overbilling_action == "reject")


def blockers(codes: list[str]) -> list[str]:
    """Codes a reviewer cannot approve over."""
    return [c for c in codes if rule(c).category != OVERRIDABLE]
