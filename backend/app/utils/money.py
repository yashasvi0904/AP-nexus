"""Exact money helpers. All financial arithmetic in AP Nexus goes through Decimal."""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0")

_CURRENCY_TOKENS = re.compile(r"(₹|rs\.?|inr|/-)", re.IGNORECASE)


def to_decimal(value: object) -> Decimal | None:
    """Parse amounts like '₹1,18,000.00', 'Rs. 1,18,000/-', '118000', '(1,500.00)'.

    Returns None for empty/unparseable input — never guesses. Floats are rejected because a
    float has already lost precision before it reaches us.
    """
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        raise TypeError("Refusing float money value; pass str or Decimal")
    text = str(value).strip()
    if not text:
        return None
    negative = text.startswith("(") and text.endswith(")")
    text = _CURRENCY_TOKENS.sub("", text).strip("() ").replace(",", "").replace(" ", "")
    if text.startswith("-"):
        negative, text = True, text[1:]
    if not re.fullmatch(r"\d+(\.\d+)?", text):
        return None
    try:
        d = Decimal(text)
    except InvalidOperation:
        return None
    return -d if negative else d


def q2(value: Decimal) -> Decimal:
    """Quantise to paise using commercial rounding (half-up), as on Indian tax invoices."""
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def pct_diff(actual: Decimal, reference: Decimal) -> Decimal | None:
    """Percentage by which `actual` differs from `reference` (positive = above)."""
    if reference == 0:
        return None
    return ((actual - reference) / reference * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def format_inr(value: Decimal | None, symbol: bool = True) -> str:
    """Indian digit grouping: 1,15,000.00"""
    if value is None:
        return "—"
    v = q2(value)
    sign = "-" if v < 0 else ""
    whole, frac = f"{abs(v):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return f"{sign}{'₹' if symbol else ''}{whole}.{frac}"


def fmt_num(value: Decimal | None) -> str:
    """Human number for messages: no exponent, no trailing zeros, thousands separators.
    (Decimal.normalize() alone renders 7500 as '7.5E+3' and 20 as '2E+1'.)"""
    if value is None:
        return "—"
    d = value.normalize()
    text = f"{d:,f}"
    return text.rstrip("0").rstrip(".") if "." in text else text
