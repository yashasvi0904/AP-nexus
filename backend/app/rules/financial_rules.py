"""Stage 8 — invoice arithmetic, in Decimal. Never delegated to an LLM."""
from __future__ import annotations

from decimal import Decimal

from app.services.checks import CheckResult, issue, passed
from app.services.facts import InvoiceFacts
from app.utils.discounts import effective_unit_price
from app.utils.money import format_inr, fmt_num

STAGE = "arithmetic"
Z = Decimal("0")


def check_arithmetic(facts: InvoiceFacts, tol: Decimal) -> list[CheckResult]:
    checks: list[CheckResult] = []

    # 1. Each line: quantity × unit price = line total -------------------------------------------
    lines_ok = bool(facts.lines)
    for ln in facts.lines:
        label = f"Line {ln.line_no}"
        if ln.quantity is None or ln.unit_price is None or ln.line_total is None:
            lines_ok = False
            checks.append(issue(STAGE, "LINE_TOTAL", "uncertain", "LINE_VALUES_INCOMPLETE", "medium",
                                f"{label}: quantity, unit price or total missing — cannot verify"))
            continue
        eff = effective_unit_price(ln.quantity, ln.unit_price, discount_amount=ln.discount_amount,
                                   discount_pct=ln.discount_pct, discount_per_unit=ln.discount_per_unit)
        expected = eff.net_line_total  # line totals are NET of the line discount
        price_txt = f"({eff.describe()})" if eff.discounted else format_inr(ln.unit_price)
        if abs(expected - ln.line_total) > tol:
            lines_ok = False
            checks.append(issue(STAGE, "LINE_TOTAL", "fail", "LINE_ARITHMETIC_MISMATCH", "high",
                                f"{label}: {fmt_num(ln.quantity)} × {price_txt} = {format_inr(expected)}, "
                                f"but the line says {format_inr(ln.line_total)}", expected=expected, actual=ln.line_total,
                                evidence=eff.as_dict()))
        else:
            checks.append(passed(STAGE, "LINE_TOTAL", f"{label}: {fmt_num(ln.quantity)} × {price_txt} = "
                                 f"{format_inr(ln.line_total)}", evidence=eff.as_dict() if eff.discounted else {}))
    if not facts.lines:
        checks.append(issue(STAGE, "LINE_TOTAL", "uncertain", "LINES_NOT_AVAILABLE", "medium",
                            "No line items extracted — totals can only be checked against each other"))

    lines_sum = sum((ln.line_total for ln in facts.lines if ln.line_total is not None), Z)
    discount, freight = facts.discount or Z, facts.freight or Z
    # A header "Discount" row that merely totals the line discounts is already inside the net line
    # totals — subtracting it again would apply the discount twice (and understate tax).
    line_disc_total = Z
    for ln in facts.lines:
        if ln.quantity is not None and ln.unit_price is not None:
            e = effective_unit_price(ln.quantity, ln.unit_price, discount_amount=ln.discount_amount,
                                     discount_pct=ln.discount_pct, discount_per_unit=ln.discount_per_unit)
            if e.discounted:
                line_disc_total += ln.quantity * ln.unit_price - e.net_line_total
    if discount and line_disc_total and abs(discount - line_disc_total) <= tol:
        checks.append(passed(STAGE, "DISCOUNT", f"Header discount {format_inr(discount)} = sum of line discounts — already "
                             "included in the net line totals, not deducted again"))
        discount = Z

    # 2. Lines → taxable value ----------------------------------------------------------------------
    printed_base = facts.taxable_value if facts.taxable_value is not None else facts.subtotal
    base_label = "Taxable value" if facts.taxable_value is not None else "Sub total"
    if facts.lines and lines_ok and printed_base is not None:
        expected_base = lines_sum - discount + freight if facts.taxable_value is not None else lines_sum
        if abs(expected_base - printed_base) > tol:
            checks.append(issue(STAGE, "TAXABLE_VALUE", "fail", "SUBTOTAL_MISMATCH", "high",
                                f"{base_label} {format_inr(printed_base)} ≠ sum of lines {format_inr(lines_sum)}"
                                + (f" − discount {format_inr(discount)}" if discount else "")
                                + (f" + charges {format_inr(freight)}" if freight else "")
                                + f" = {format_inr(expected_base)}", expected=expected_base, actual=printed_base))
        else:
            checks.append(passed(STAGE, "TAXABLE_VALUE", f"{base_label} {format_inr(printed_base)} = sum of {len(facts.lines)} line(s)"
                                 + (" after discount/charges" if discount or freight else "")))

    # 3. Grand total -----------------------------------------------------------------------------------
    base = printed_base if printed_base is not None else (lines_sum - discount + freight if facts.lines else None)
    if facts.grand_total is None or base is None:
        checks.append(issue(STAGE, "GRAND_TOTAL", "uncertain", "TOTAL_NOT_VERIFIABLE", "medium",
                            "Grand total or taxable base missing — cannot verify the total"))
    else:
        if facts.taxable_value is None and facts.subtotal is not None:
            base = facts.subtotal - discount + freight  # (discount already zeroed if it only summarised line discounts)
        taxes = (facts.cgst or Z) + (facts.sgst or Z) + (facts.igst or Z) + (facts.other_tax or Z)
        expected = base + taxes + (facts.round_off or Z)
        if abs(expected - facts.grand_total) > tol:
            checks.append(issue(STAGE, "GRAND_TOTAL", "fail", "TOTAL_MISMATCH", "high",
                                f"Grand total {format_inr(facts.grand_total)} ≠ {format_inr(base)} + tax {format_inr(taxes)}"
                                + (f" + round-off {format_inr(facts.round_off)}" if facts.round_off else "")
                                + f" = {format_inr(expected)} (difference {format_inr(facts.grand_total - expected)})",
                                expected=expected, actual=facts.grand_total))
        else:
            checks.append(passed(STAGE, "GRAND_TOTAL", f"Grand total {format_inr(facts.grand_total)} = {format_inr(base)} + tax "
                                 f"{format_inr(taxes)}" + (f" + round-off {format_inr(facts.round_off)}" if facts.round_off else "")))

    # 4. Round-off sanity ---------------------------------------------------------------------------------
    if facts.round_off is not None and abs(facts.round_off) > Decimal("1"):
        checks.append(issue(STAGE, "ROUND_OFF", "warn", "ROUND_OFF_EXCESSIVE", "medium",
                            f"Round-off of {format_inr(facts.round_off)} exceeds ₹1 — rounding should only absorb paise"))
    return checks
