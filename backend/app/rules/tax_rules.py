"""Indian GST rules as pure functions (no DB, no LLM)."""
from __future__ import annotations

import re
from decimal import Decimal

from app.utils.money import q2


def supply_type(supplier_state: str, place_of_supply: str) -> str:
    """Intra-state (CGST + SGST) when supplier and place of supply are in the same state, else inter-state (IGST)."""
    return "intra" if supplier_state == place_of_supply else "inter"


def hsn_format(code: str | None) -> tuple[bool, str]:
    """SAC: 6 digits starting '99'. HSN: 4, 6 or 8 digits (2-digit chapters are not specific enough)."""
    if not code:
        return False, "missing"
    if not re.fullmatch(r"\d+", code):
        return False, "non-numeric"
    if code.startswith("99"):
        return (len(code) == 6, "SAC")
    return (len(code) in (4, 6, 8), "HSN")


def expected_tax(groups: dict[Decimal, Decimal], mode: str) -> dict[str, Decimal]:
    """Tax per head from {rate: taxable amount}. Intra-state splits each rate group in half (rounded per head)."""
    cgst = sgst = igst = Decimal("0")
    for rate, base in groups.items():
        if mode == "intra":
            half = q2(base * rate / 200)
            cgst += half
            sgst += half
        else:
            igst += q2(base * rate / 100)
    return {"cgst": cgst, "sgst": sgst, "igst": igst, "total": cgst + sgst + igst}


def fiscal_year(d) -> str:
    """Indian financial year (April–March), e.g. 14-Nov-2026 → '2026-27'."""
    start = d.year if d.month >= 4 else d.year - 1
    return f"{start}-{str(start + 1)[-2:]}"
