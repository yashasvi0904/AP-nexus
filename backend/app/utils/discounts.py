"""Line-discount handling: effective unit price after the discount actually printed on the line.

Convention used throughout AP Nexus: an invoice line's `line_total` is the NET amount of the line
(after its line discount, before GST). Tax is computed on net line totals, so a discount is applied
exactly once — never again to the tax base.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.utils.money import to_decimal

FOUR = Decimal("0.0001")
Z = Decimal("0")


@dataclass
class ParsedDiscount:
    kind: str | None  # pct | per_unit | amount | None
    value: Decimal | None


def parse_discount(raw: str | None) -> ParsedDiscount:
    """'10%' → pct 10; '₹5/unit', 'Rs 5 per unit', '5 each' → per_unit 5; '1,000.00' → amount 1000."""
    if raw is None or not str(raw).strip():
        return ParsedDiscount(None, None)
    text = str(raw).strip().lower()
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*%", text)
    if m:
        return ParsedDiscount("pct", Decimal(m.group(1)).copy_abs())
    per_unit = re.search(r"/\s*(unit|pc|pcs|nos|no|ea|each|ream|box|set)\b|per\s+(unit|piece|pc|item)|\beach\b", text)
    amount = to_decimal(re.sub(r"(/\s*\w+|per\s+\w+|each|off|less|discount|disc\.?)", " ", text).strip())
    if amount is None:
        return ParsedDiscount(None, None)
    return ParsedDiscount("per_unit" if per_unit else "amount", amount.copy_abs())


@dataclass
class EffectivePrice:
    printed_unit_price: Decimal
    effective_unit_price: Decimal          # exact (4 dp) — used for comparisons
    discount_kind: str | None
    discount_value: Decimal | None
    discount_per_unit_effective: Decimal   # what the discount amounts to per unit
    net_line_total: Decimal | None         # quantity × effective price, rounded to paise

    @property
    def discounted(self) -> bool:
        return self.discount_kind is not None

    def describe(self) -> str:
        from app.utils.money import format_inr

        if not self.discounted:
            return format_inr(self.printed_unit_price)
        how = {"pct": f"less {self.discount_value.normalize():f}%", "per_unit": f"less {format_inr(self.discount_value)}/unit",
               "amount": f"less line discount {format_inr(self.discount_value)}"}[self.discount_kind]
        return f"{format_inr(self.printed_unit_price)} {how} = {format_inr(self.effective_unit_price)}"

    def as_dict(self) -> dict:
        return {"printed_unit_price": str(self.printed_unit_price), "effective_unit_price": str(self.effective_unit_price),
                "discount_kind": self.discount_kind, "discount_value": str(self.discount_value) if self.discount_value is not None else None,
                "discount_per_unit": str(self.discount_per_unit_effective),
                "net_line_total": str(self.net_line_total) if self.net_line_total is not None else None}


def effective_unit_price(quantity: Decimal | None, unit_price: Decimal, *, discount_amount: Decimal | None = None,
                         discount_pct: Decimal | None = None, discount_per_unit: Decimal | None = None) -> EffectivePrice:
    """Apply exactly one printed line discount (precedence: per-unit, percentage, absolute line amount)."""
    if discount_per_unit:
        kind, value, per_unit = "per_unit", discount_per_unit, discount_per_unit
    elif discount_pct:
        kind, value, per_unit = "pct", discount_pct, unit_price * discount_pct / 100
    elif discount_amount and quantity:
        kind, value, per_unit = "amount", discount_amount, discount_amount / quantity
    else:
        kind, value, per_unit = None, None, Z
    eff = (unit_price - per_unit).quantize(FOUR, rounding=ROUND_HALF_UP)
    net = None
    if quantity is not None:
        gross = quantity * unit_price
        if kind == "amount":
            net = (gross - discount_amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        else:
            net = (quantity * (unit_price - per_unit)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return EffectivePrice(unit_price, eff, kind, value, per_unit.quantize(FOUR, rounding=ROUND_HALF_UP), net)
