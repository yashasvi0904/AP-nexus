"""Parsing helpers for values as printed on Indian invoices. Return None rather than guess."""
from __future__ import annotations

import re
from datetime import date

from app.utils.gstin import STATE_CODES

_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
DATE_PATTERN = re.compile(
    r"\b(\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-\s/.]?[A-Za-z]{3,9}[-\s/.,]*\d{2,4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})\b"
)
# Never start a match mid-number: not after a word char, '.', or ',' (else "1,41,600.00" could yield "41,600.00").
AMOUNT_PATTERN = re.compile(r"(?<![\w.,])-?\(?(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d{1,2})?\)?(?![\w%])")
_STATE_BY_NAME = {name.lower(): code for code, name in STATE_CODES.items()}


def _year(y: str) -> int:
    v = int(y)
    return v + 2000 if v < 100 else v


def parse_date(raw: str | None) -> date | None:
    """Day-first (Indian convention). '14-11-2026', '14/11/26', '2026-11-14', '14 Nov 2026', 'Nov 14, 2026'."""
    if not raw:
        return None
    s = raw.strip().replace(",", " ")
    try:
        m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
        if m:
            return date(int(m[1]), int(m[2]), int(m[3]))
        m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})", s)
        if m:
            return date(_year(m[3]), int(m[2]), int(m[1]))
        m = re.fullmatch(r"(\d{1,2})[-\s/.]*([A-Za-z]{3,9})[-\s/.]*(\d{2,4})", s)
        if m and m[2][:3].lower() in _MONTHS:
            return date(_year(m[3]), _MONTHS[m[2][:3].lower()], int(m[1]))
        m = re.fullmatch(r"([A-Za-z]{3,9})\s+(\d{1,2})\s+(\d{4})", re.sub(r"\s+", " ", s))
        if m and m[1][:3].lower() in _MONTHS:
            return date(int(m[3]), _MONTHS[m[1][:3].lower()], int(m[2]))
    except ValueError:
        return None
    return None


def find_date(text: str) -> tuple[str, date] | None:
    for m in DATE_PATTERN.finditer(text):
        d = parse_date(m.group(1))
        if d:
            return m.group(1), d
    return None


def amounts_in(text: str) -> list[str]:
    """Amount-like tokens, excluding percentages, years in dates, and HSN-looking codes is the caller's job."""
    return [m.group(0) for m in AMOUNT_PATTERN.finditer(text)]


def state_code_from_text(raw: str | None) -> str | None:
    """'Karnataka (29)' / 'Karnataka' / 'Code: 29' / '29' -> '29'."""
    if not raw:
        return None
    m = re.search(r"\b(\d{2})\b", raw)
    if m and m.group(1) in STATE_CODES:
        return m.group(1)
    lowered = raw.lower()
    for name, code in _STATE_BY_NAME.items():
        if name in lowered:
            return code
    return None


def squash(text: str | None) -> str:
    """Lowercase with all whitespace removed — OCR often drops or inserts spaces."""
    return re.sub(r"\s+", "", text or "").lower()


def digits(text: str | None) -> str:
    return re.sub(r"[^\d.]", "", text or "").rstrip(".")
