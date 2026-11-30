"""Stage 7 — GST & HSN/SAC validation: independent recomputation of the tax the invoice should carry."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import TaxReference, Vendor
from app.rules.tax_rules import expected_tax, hsn_format, supply_type
from app.services.checks import CheckResult, issue, passed
from app.services.facts import InvoiceFacts
from app.utils.gstin import STATE_CODES, validate_gstin
from app.utils.money import format_inr, fmt_num

STAGE = "tax"
Z = Decimal("0")


def rate_for(db: Session, code: str, on: date | None) -> TaxReference | None:
    on = on or date.today()
    q = (select(TaxReference).where(TaxReference.code == code, TaxReference.effective_from <= on,
                                    or_(TaxReference.effective_to.is_(None), TaxReference.effective_to >= on))
         .order_by(TaxReference.effective_from.desc()))
    return db.scalars(q).first()


def _state(code: str | None) -> str:
    return f"{STATE_CODES.get(code, '?')} ({code})" if code else "unknown"


def validate_tax(db: Session, facts: InvoiceFacts, vendor: Vendor | None, *, company_state: str, tax_tol: Decimal) -> tuple[list[CheckResult], dict]:
    checks: list[CheckResult] = []
    info: dict = {}

    # 1. Supply type ----------------------------------------------------------------------------
    gv = validate_gstin(facts.vendor_gstin)
    supplier = vendor.state_code if vendor else (gv.state_code if gv.is_valid else None)
    pos, basis = facts.place_of_supply, "place of supply printed on the invoice"
    if not pos:
        pos, basis = company_state, "our registered state (place of supply not printed)"
    if supplier is None:
        checks.append(issue(STAGE, "SUPPLY_TYPE", "uncertain", "TAX_SUPPLY_TYPE_UNKNOWN", "high",
                            "Supplier state unknown (no verified vendor or valid GSTIN) — cannot determine CGST/SGST vs IGST"))
        return checks, info
    mode = supply_type(supplier, pos)
    info.update(mode=mode, supplier_state=supplier, place_of_supply=pos)
    checks.append(passed(STAGE, "SUPPLY_TYPE", f"{'Intra' if mode == 'intra' else 'Inter'}-state supply: {_state(supplier)} → "
                         f"{_state(pos)} (based on {basis}) — {'CGST + SGST' if mode == 'intra' else 'IGST'} applies",
                         actual=mode, evidence={"supplier_state": supplier, "place_of_supply": pos, "basis": basis}))

    cgst, sgst, igst = facts.cgst or Z, facts.sgst or Z, facts.igst or Z
    charged_total = cgst + sgst + igst + (facts.other_tax or Z)

    # 2. Tax heads ------------------------------------------------------------------------------
    if mode == "intra" and igst > 0:
        checks.append(issue(STAGE, "TAX_HEADS", "fail", "TAX_TYPE_MISMATCH", "high",
                            f"Intra-state supply must carry CGST + SGST, but the invoice charges IGST {format_inr(igst)}",
                            expected="CGST + SGST", actual={"cgst": cgst, "sgst": sgst, "igst": igst}))
    elif mode == "inter" and (cgst > 0 or sgst > 0):
        checks.append(issue(STAGE, "TAX_HEADS", "fail", "TAX_TYPE_MISMATCH", "high",
                            f"Inter-state supply must carry IGST, but the invoice charges CGST {format_inr(cgst)} + SGST {format_inr(sgst)}",
                            expected="IGST", actual={"cgst": cgst, "sgst": sgst, "igst": igst}))
    elif charged_total == 0:
        checks.append(issue(STAGE, "TAX_HEADS", "warn", "NO_TAX_CHARGED", "medium", "No GST is charged on this invoice"))
    else:
        checks.append(passed(STAGE, "TAX_HEADS", f"Correct tax heads charged ({'CGST + SGST' if mode == 'intra' else 'IGST'})"))
    if mode == "intra" and cgst != sgst and igst == 0:
        checks.append(issue(STAGE, "CGST_SGST_EQUAL", "fail", "CGST_SGST_UNEQUAL", "high",
                            f"CGST {format_inr(cgst)} and SGST {format_inr(sgst)} must be equal", actual={"cgst": cgst, "sgst": sgst}))

    # 3. HSN/SAC and rates, per line --------------------------------------------------------------
    groups: dict[Decimal, Decimal] = defaultdict(lambda: Z)
    rates_ok = True
    for ln in facts.lines:
        ok, kind = hsn_format(ln.hsn_sac)
        label = f"Line {ln.line_no} ({(ln.description or '')[:40]})"
        if not ok:
            rates_ok = False
            checks.append(issue(STAGE, "HSN_SAC_VALID", "uncertain", "HSN_MISSING" if kind == "missing" else "HSN_INVALID_FORMAT",
                                "medium", f"{label}: HSN/SAC '{ln.hsn_sac or ''}' is {kind if kind != 'missing' else 'missing'} — rate cannot be verified"))
            continue
        ref = rate_for(db, ln.hsn_sac, facts.invoice_date)
        if ref is None:
            rates_ok = False
            checks.append(issue(STAGE, "HSN_SAC_VALID", "uncertain", "HSN_UNKNOWN", "medium",
                                f"{label}: {kind} {ln.hsn_sac} is not in the configured tax reference — rate cannot be verified"))
            continue
        checks.append(passed(STAGE, "HSN_SAC_VALID", f"{label}: {kind} {ln.hsn_sac} → {fmt_num(ref.gst_rate)}% "
                             f"({ref.description}; dataset {ref.dataset_version}, illustrative)",
                             evidence={"code": ln.hsn_sac, "rate": ref.gst_rate, "dataset": ref.dataset_version}))
        if ln.gst_rate is not None and ln.gst_rate != ref.gst_rate:
            checks.append(issue(STAGE, "LINE_GST_RATE", "fail", "GST_RATE_MISMATCH", "high",
                                f"{label}: printed rate {fmt_num(ln.gst_rate)}% ≠ configured {fmt_num(ref.gst_rate)}% for {ln.hsn_sac}",
                                expected=ref.gst_rate, actual=ln.gst_rate))
        if ln.line_total is not None:
            groups[ref.gst_rate] += ln.line_total

    # 4. Recompute tax amounts ----------------------------------------------------------------------
    base_lines = sum(groups.values(), Z)
    taxable = facts.taxable_value if facts.taxable_value is not None else facts.subtotal
    if not facts.lines or not rates_ok or not groups:
        checks.append(issue(STAGE, "TAX_AMOUNT", "uncertain", "TAX_NOT_VERIFIABLE", "medium",
                            "Tax amount could not be recomputed (missing line items or unverifiable HSN/SAC rates)"))
        return checks, info
    if taxable is not None and taxable != base_lines and len(groups) == 1:
        # discounts/charges change the base; with a single rate the printed taxable value is the base
        groups = {next(iter(groups)): taxable}
    exp = expected_tax(groups, mode)
    info["expected"] = exp
    rate_txt = ", ".join(f"{fmt_num(r)}% on {format_inr(b)}" for r, b in groups.items())
    if abs(charged_total - exp["total"]) > tax_tol:
        checks.append(issue(STAGE, "TAX_AMOUNT", "fail", "TAX_AMOUNT_MISMATCH", "high",
                            f"Tax charged {format_inr(charged_total)} ≠ expected {format_inr(exp['total'])} ({rate_txt}); "
                            f"difference {format_inr(charged_total - exp['total'])}",
                            expected=exp, actual={"cgst": cgst, "sgst": sgst, "igst": igst, "total": charged_total}))
    else:
        head_ok = (mode == "intra" and igst == 0) or (mode == "inter" and cgst == 0 and sgst == 0)
        if head_ok:
            detail = (f"CGST {format_inr(cgst)} + SGST {format_inr(sgst)}" if mode == "intra" else f"IGST {format_inr(igst)}")
            checks.append(passed(STAGE, "TAX_AMOUNT", f"{detail} matches the recomputed tax ({rate_txt})", expected=exp))
        else:
            want = (f"CGST {format_inr(exp['cgst'])} + SGST {format_inr(exp['sgst'])}" if mode == "intra" else f"IGST {format_inr(exp['igst'])}")
            checks.append(passed(STAGE, "TAX_AMOUNT", f"Total tax {format_inr(charged_total)} is the right amount ({rate_txt}) "
                                 f"but under the wrong head — should be {want}", expected=exp))
    return checks, info
