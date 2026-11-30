"""Normalisation used for matching (invoice numbers, vendor names, PO references)."""
from __future__ import annotations

import re
import unicodedata

_LEGAL_SUFFIXES = {
    "pvt", "private", "ltd", "limited", "llp", "inc", "co", "company", "corp", "corporation",
    "the", "and", "m/s", "ms",
}
_INVOICE_PREFIX_WORDS = re.compile(r"^(TAX)?(INVOICE|INV|BILL)(NO|NUMBER|#)?", re.IGNORECASE)


def _ascii(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def normalize_invoice_number(raw: str | None) -> str | None:
    """Strict form: uppercase alphanumerics only. 'inv/26-27/0042' -> 'INV26270042'."""
    if not raw:
        return None
    cleaned = re.sub(r"[^A-Z0-9]", "", _ascii(raw).upper())
    return cleaned or None


def loose_invoice_number(raw: str | None) -> str | None:
    """Looser form for *probable* duplicate detection: also drops a leading 'INV'/'INVOICE NO'
    prefix and leading zeros in each digit run. 'INV-0042' and '42' collide here but NOT in the
    strict form — a loose-only match is evidence for 'probable', never for 'confirmed'."""
    strict = normalize_invoice_number(raw)
    if not strict:
        return None
    body = _INVOICE_PREFIX_WORDS.sub("", strict) or strict
    return re.sub(r"\d+", lambda m: str(int(m.group(0))), body)


# Characters OCR engines routinely confuse with digits (seen in testing: "SOS" read as "S0S").
_OCR_TO_DIGIT = str.maketrans({"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "S": "5", "B": "8", "Z": "2", "G": "6"})


def ocr_canonical(raw: str | None) -> str | None:
    """Collapse OCR-confusable characters so 'SOS/26-27/1142' and 'S0S/26-27/1142' compare equal.
    Only ever used to *flag* possible matches (with other corroborating signals) — never to rewrite data."""
    strict = normalize_invoice_number(raw)
    return strict.translate(_OCR_TO_DIGIT) if strict else None


def normalize_po_number(raw: str | None) -> str | None:
    """'po 2026/0101' -> 'PO-2026-0101' when it fits our PO pattern, else strict alnum upper."""
    if not raw:
        return None
    text = _ascii(raw).upper()
    m = re.search(r"PO\W*(\d{4})\W*(\d{3,5})", text)
    if m:
        return f"PO-{m.group(1)}-{m.group(2).zfill(4)}"
    cleaned = re.sub(r"[^A-Z0-9-]", "", text)
    return cleaned or None


def normalize_vendor_name(raw: str | None) -> str | None:
    """'M/s. Sahyadri Office Supplies Pvt. Ltd.' -> 'sahyadri office supplies'"""
    if not raw:
        return None
    text = _ascii(raw).lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9/ ]", " ", text)
    tokens = [t for t in text.split() if t not in _LEGAL_SUFFIXES]
    return " ".join(tokens) or None
