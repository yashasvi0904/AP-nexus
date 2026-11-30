"""Stage 6 — vendor verification and GST registration checks.

Identity is established by GSTIN (the strongest identifier), not by name. A name that matches one
vendor while the GSTIN belongs to another (or to nobody) is a red flag — the classic pattern for
look-alike vendors and bank-detail fraud — never a tie-break in favour of the name.
"""
from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Vendor
from app.services.checks import CheckResult, issue, passed
from app.services.facts import InvoiceFacts
from app.services.gst_registry import get_registry
from app.utils.gstin import STATE_CODES, normalize_gstin, validate_gstin
from app.utils.normalize import normalize_vendor_name

STAGE = "vendor"
_OCR_PAIRS = {frozenset(p) for p in (("0", "O"), ("1", "I"), ("1", "L"), ("5", "S"), ("8", "B"), ("2", "Z"), ("6", "G"), ("0", "D"))}


@dataclass
class VendorResolution:
    vendor: Vendor | None
    method: str  # gstin_exact | gstin_ocr_variant | name_only | none
    name_score: float = 0.0
    name_candidate: Vendor | None = None
    notes: list[str] = field(default_factory=list)


def name_similarity(a: str | None, b: str | None) -> float:
    na, nb = normalize_vendor_name(a), normalize_vendor_name(b)
    if not na or not nb:
        return 0.0
    # OCR often drops spaces ("ServicesPvt"), so compare without them
    return difflib.SequenceMatcher(None, na.replace(" ", ""), nb.replace(" ", "")).ratio()


def best_name_score(name: str | None, v: Vendor) -> float:
    return max([name_similarity(name, n) for n in [v.legal_name, v.trade_name, *(v.aliases or [])] if n] or [0.0])


def _ocr_variant(a: str, b: str, max_diff: int = 2) -> bool:
    """True if a and b differ only in ≤ max_diff OCR-confusable characters."""
    if len(a) != len(b):
        return False
    diffs = [(x, y) for x, y in zip(a, b) if x != y]
    return 0 < len(diffs) <= max_diff and all(frozenset(d) in _OCR_PAIRS for d in diffs)


def resolve_vendor(db: Session, gstin: str | None, name: str | None) -> VendorResolution:
    vendors = list(db.scalars(select(Vendor)))
    best_named = max(vendors, key=lambda v: best_name_score(name, v), default=None)
    best_score = best_name_score(name, best_named) if best_named else 0.0
    if gstin:
        exact = next((v for v in vendors if v.gstin == gstin), None)
        if exact:
            return VendorResolution(exact, "gstin_exact", best_name_score(name, exact), best_named)
        variant = next((v for v in vendors if v.gstin and _ocr_variant(gstin, v.gstin)), None)
        if variant:
            return VendorResolution(variant, "gstin_ocr_variant", best_name_score(name, variant), best_named,
                                    [f"Printed GSTIN {gstin} differs from master {variant.gstin} only by OCR-confusable characters"])
    if best_named and best_score >= 0.85:
        return VendorResolution(None, "name_only", best_score, best_named)
    return VendorResolution(None, "none", best_score, best_named)


def suggest_vendor(db: Session, *, printed_gstin: str | None, gstin_confidence: float | None, gstin_evidence: str | None,
                   vendor_name: str | None, name_confidence: float | None) -> dict | None:
    """Probable vendor for an invoice that stopped before verification (e.g. low-confidence GSTIN).

    Output is an UNVERIFIED hint for the reviewer only. It is never used to set the invoice's vendor,
    pass a check, or approve anything; the extracted values and their OCR confidence are copied
    through unchanged so the reviewer sees exactly what was read.
    """
    g = normalize_gstin(printed_gstin)
    res = resolve_vendor(db, g, vendor_name)
    cand = res.vendor or (res.name_candidate if res.method == "name_only" else None)
    if cand is None:
        return None
    diffs = []
    if res.method == "gstin_ocr_variant":
        diffs = [{"position": i + 1, "printed": a, "registered": b} for i, (a, b) in enumerate(zip(g, cand.gstin)) if a != b]
        basis = (f"Printed GSTIN {g} differs from {cand.vendor_code}'s registered GSTIN {cand.gstin} only by OCR-confusable "
                 "characters (" + ", ".join(f"pos {d['position']}: '{d['printed']}' vs '{d['registered']}'" for d in diffs) + ")")
    elif res.method == "gstin_exact":
        conf_txt = f" (read with confidence {gstin_confidence:.2f})" if gstin_confidence is not None else ""
        basis = (f"Printed GSTIN {g}{conf_txt} equals {cand.vendor_code}'s registered GSTIN; vendor verification did not run "
                 "because the invoice stopped at an earlier stage")
    else:
        basis = (f"Vendor name '{vendor_name}' resembles {cand.vendor_code} {cand.legal_name} (similarity {res.name_score:.2f}); "
                 "the GSTIN did not match any vendor")
    return {
        "verified": False,
        "used_for_verification": False,
        "note": "Unverified suggestion for the reviewer — not used to identify the vendor, pass any check or approve the invoice.",
        "vendor_id": cand.id, "vendor_code": cand.vendor_code, "legal_name": cand.legal_name, "vendor_status": cand.status,
        "registered_gstin": cand.gstin, "method": res.method, "basis": basis, "character_differences": diffs,
        "name_similarity": round(res.name_score, 3),
        "extracted": {"gstin": printed_gstin, "gstin_confidence": gstin_confidence, "gstin_evidence": gstin_evidence,
                      "vendor_name": vendor_name, "vendor_name_confidence": name_confidence},
    }


def verify_vendor(db: Session, facts: InvoiceFacts, *, company_gstin: str, registry_mode: str, data_dir: Path,
                  name_min: float) -> tuple[list[CheckResult], VendorResolution]:
    checks: list[CheckResult] = []
    g = facts.vendor_gstin
    v = validate_gstin(g)

    # 1. GSTIN structure ------------------------------------------------------------------
    if v.is_valid:
        checks.append(passed(STAGE, "GSTIN_STRUCTURE", f"GSTIN {g} is structurally valid ({v.state_name}, {v.entity_type})",
                             actual=g, evidence=v.as_dict()))
    elif facts.vendor_gstin_from_text_layer:
        checks.append(issue(STAGE, "GSTIN_STRUCTURE", "fail", "GSTIN_INVALID", "critical",
                            f"GSTIN {g} is invalid: {'; '.join(v.errors)}. It was read from the PDF's text layer, so this is "
                            "what the vendor printed — not an OCR error.", actual=g, evidence={**v.as_dict(), "definitive": True}))
    else:
        checks.append(issue(STAGE, "GSTIN_STRUCTURE", "uncertain", "GSTIN_POSSIBLE_MISREAD", "high",
                            f"GSTIN {g} fails validation ({'; '.join(v.errors)}); it was read by OCR and may be misread.",
                            actual=g, evidence=v.as_dict()))

    # 2. Vendor master ---------------------------------------------------------------------
    res = resolve_vendor(db, g, facts.vendor_name)
    vendor = res.vendor
    if res.method == "gstin_exact":
        checks.append(passed(STAGE, "VENDOR_MASTER_MATCH", f"Matched vendor {vendor.vendor_code} {vendor.legal_name} by GSTIN",
                             evidence={"vendor_id": vendor.id, "method": "gstin_exact"}))
    elif res.method == "gstin_ocr_variant":
        checks.append(issue(STAGE, "VENDOR_MASTER_MATCH", "warn", "VENDOR_GSTIN_OCR_MATCH", "medium",
                            f"Probable match to {vendor.vendor_code} {vendor.legal_name}: " + res.notes[0],
                            expected=vendor.gstin, actual=g, evidence={"vendor_id": vendor.id, "method": res.method}))
    elif res.method == "name_only":
        cand = res.name_candidate
        checks.append(issue(STAGE, "VENDOR_MASTER_MATCH", "fail", "VENDOR_NAME_GSTIN_CONFLICT", "high",
                            f"The name matches {cand.vendor_code} {cand.legal_name} (similarity {res.name_score:.2f}) but the "
                            f"invoice GSTIN {g} is not that vendor's registered GSTIN {cand.gstin}. Possible look-alike or "
                            "changed registration — verify with the vendor before any payment.",
                            expected=cand.gstin, actual=g, evidence={"candidate_vendor_id": cand.id, "name_score": round(res.name_score, 3)}))
    else:
        checks.append(issue(STAGE, "VENDOR_MASTER_MATCH", "fail", "VENDOR_UNKNOWN", "high",
                            f"No vendor in the master matches GSTIN {g} or the name '{facts.vendor_name}'. Route to vendor onboarding.",
                            actual={"gstin": g, "name": facts.vendor_name}))

    if vendor is not None:
        # 3. Status --------------------------------------------------------------------------
        if vendor.status == "active":
            checks.append(passed(STAGE, "VENDOR_STATUS", f"{vendor.vendor_code} is an active, approved vendor", actual="active"))
        elif vendor.status == "blocked":
            checks.append(issue(STAGE, "VENDOR_STATUS", "fail", "VENDOR_BLOCKED", "critical",
                                f"{vendor.vendor_code} {vendor.legal_name} is BLOCKED: {vendor.status_reason or 'no reason recorded'}",
                                expected="active", actual="blocked", evidence={"definitive": True}))
        else:
            checks.append(issue(STAGE, "VENDOR_STATUS", "fail", "VENDOR_INACTIVE", "high",
                                f"{vendor.vendor_code} {vendor.legal_name} is {vendor.status}: {vendor.status_reason or ''}".strip(),
                                expected="active", actual=vendor.status))
        # 4. Name consistency ----------------------------------------------------------------
        if res.name_score >= name_min:
            checks.append(passed(STAGE, "VENDOR_NAME_CONSISTENCY",
                                 f"Invoice name '{facts.vendor_name}' matches master (similarity {res.name_score:.2f})"))
        else:
            checks.append(issue(STAGE, "VENDOR_NAME_CONSISTENCY", "warn", "VENDOR_NAME_MISMATCH", "medium",
                                f"Invoice name '{facts.vendor_name}' differs from master '{vendor.legal_name}' "
                                f"(similarity {res.name_score:.2f} < {name_min:.2f})",
                                expected=vendor.legal_name, actual=facts.vendor_name))
        # 5. GSTIN state vs registered state -------------------------------------------------------
        if g and v.state_code and v.state_code != vendor.state_code:
            checks.append(issue(STAGE, "GSTIN_STATE_CONSISTENCY", "fail", "GSTIN_STATE_MISMATCH", "high",
                                f"GSTIN state {v.state_code} ({v.state_name}) ≠ vendor's registered state "
                                f"{vendor.state_code} ({STATE_CODES.get(vendor.state_code)})", expected=vendor.state_code, actual=v.state_code))
        else:
            checks.append(passed(STAGE, "GSTIN_STATE_CONSISTENCY", f"GSTIN state {v.state_code} matches registered state"))
        # 6. Currency ------------------------------------------------------------------------
        if facts.currency is None:
            checks.append(issue(STAGE, "CURRENCY", "warn", "CURRENCY_NOT_STATED", "low",
                                f"Currency not stated on the invoice; vendor's approved currency is {vendor.approved_currency}"))
        elif facts.currency != vendor.approved_currency:
            checks.append(issue(STAGE, "CURRENCY", "fail", "CURRENCY_UNSUPPORTED", "high",
                                f"Invoice currency {facts.currency} ≠ vendor's approved currency {vendor.approved_currency}",
                                expected=vendor.approved_currency, actual=facts.currency))
        else:
            checks.append(passed(STAGE, "CURRENCY", f"Currency {facts.currency} matches vendor's approved currency"))

    # 7. GST registration status (simulated registry, labelled) -----------------------------------
    if g and v.is_valid:
        reg = get_registry(registry_mode, data_dir).lookup(g)
        ev = {"source": reg.source, "as_of": reg.as_of, "note": reg.note}
        if not reg.available:
            checks.append(issue(STAGE, "GST_REGISTRATION_STATUS", "uncertain", "GST_VERIFICATION_UNAVAILABLE", "medium",
                                f"Registration status could not be verified: {reg.note}", evidence=ev))
        elif reg.status == "Active":
            checks.append(passed(STAGE, "GST_REGISTRATION_STATUS", f"Registration Active per {reg.note} (as of {reg.as_of})", evidence=ev))
        else:
            checks.append(issue(STAGE, "GST_REGISTRATION_STATUS", "fail", "GST_REGISTRATION_INACTIVE", "critical",
                                f"GST registration is {reg.status} per {reg.note} (as of {reg.as_of})", expected="Active",
                                actual=reg.status, evidence=ev))

    # 8. Billed to us? -------------------------------------------------------------------------
    if facts.buyer_gstin is None:
        checks.append(issue(STAGE, "BUYER_ENTITY", "warn", "BUYER_GSTIN_MISSING", "low",
                            "Buyer GSTIN not found on the invoice — cannot confirm it is billed to our entity"))
    elif facts.buyer_gstin != company_gstin:
        checks.append(issue(STAGE, "BUYER_ENTITY", "fail", "BILLED_TO_WRONG_ENTITY", "high",
                            f"Invoice is billed to GSTIN {facts.buyer_gstin}, not our GSTIN {company_gstin}",
                            expected=company_gstin, actual=facts.buyer_gstin))
    else:
        checks.append(passed(STAGE, "BUYER_ENTITY", f"Billed to our GSTIN {company_gstin}"))
    return checks, res
