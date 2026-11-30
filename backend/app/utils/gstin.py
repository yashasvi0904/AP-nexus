"""GSTIN structural validation (format, state code, embedded PAN, mod-36 check digit).

IMPORTANT: a structurally valid GSTIN is NOT proof that the registration exists or is active.
Active-status verification requires the GST network / an authorised GSP and is handled by a
separate registry adapter (simulated in the prototype, and labelled as such).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
# 2-digit state + 10-char PAN + entity no. (1-9A-Z) + 'Z' (default) + check char
GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
PAN_ENTITY_TYPES = {
    "A": "Association of Persons",
    "B": "Body of Individuals",
    "C": "Company",
    "F": "Firm / LLP",
    "G": "Government",
    "H": "Hindu Undivided Family",
    "J": "Artificial Juridical Person",
    "L": "Local Authority",
    "P": "Individual",
    "T": "Trust",
    "K": "Krishi (Agricultural)",
}

STATE_CODES: dict[str, str] = {
    "01": "Jammu and Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh",
    "05": "Uttarakhand", "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh",
    "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur",
    "15": "Mizoram", "16": "Tripura", "17": "Meghalaya", "18": "Assam", "19": "West Bengal",
    "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh", "24": "Gujarat",
    "26": "Dadra and Nagar Haveli and Daman and Diu", "27": "Maharashtra", "29": "Karnataka",
    "30": "Goa", "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry",
    "35": "Andaman and Nicobar Islands", "36": "Telangana", "37": "Andhra Pradesh", "38": "Ladakh",
    "97": "Other Territory", "99": "Centre Jurisdiction",
}


def normalize_gstin(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = re.sub(r"[\s\-./]", "", raw).upper()
    return cleaned or None


def compute_check_char(first14: str) -> str:
    """Mod-36 Luhn variant used by GSTN. Factors alternate 1,2,1,2... from the left."""
    if len(first14) != 14:
        raise ValueError("check char needs exactly 14 characters")
    total = 0
    for i, ch in enumerate(first14):
        value = _CHARSET.index(ch) * (1 if i % 2 == 0 else 2)
        total += value // 36 + value % 36
    return _CHARSET[(36 - total % 36) % 36]


@dataclass
class GstinValidation:
    raw: str | None
    normalized: str | None
    is_valid: bool
    errors: list[str] = field(default_factory=list)
    state_code: str | None = None
    state_name: str | None = None
    pan: str | None = None
    entity_type: str | None = None
    expected_check_char: str | None = None

    def as_dict(self) -> dict:
        return {
            "gstin": self.normalized,
            "is_valid": self.is_valid,
            "errors": self.errors,
            "state_code": self.state_code,
            "state_name": self.state_name,
            "pan": self.pan,
            "entity_type": self.entity_type,
            "expected_check_char": self.expected_check_char,
            "note": "Structural validation only; does not confirm the registration is active.",
        }


def validate_gstin(raw: str | None) -> GstinValidation:
    g = normalize_gstin(raw)
    result = GstinValidation(raw=raw, normalized=g, is_valid=False)
    if not g:
        result.errors.append("GSTIN is missing")
        return result
    if len(g) != 15:
        result.errors.append(f"GSTIN must be 15 characters (found {len(g)})")
        return result
    if not GSTIN_RE.match(g):
        result.errors.append("GSTIN does not match the required pattern (SS + PAN + entity + Z + check)")
        # still try to report what we can
    result.state_code = g[:2]
    result.state_name = STATE_CODES.get(g[:2])
    if result.state_name is None:
        result.errors.append(f"Unknown state code '{g[:2]}'")
    result.pan = g[2:12]
    entity_char = g[5]
    result.entity_type = PAN_ENTITY_TYPES.get(entity_char)
    if result.entity_type is None:
        result.errors.append(f"Embedded PAN has invalid entity-type character '{entity_char}'")
    if all(c in _CHARSET for c in g[:14]):
        expected = compute_check_char(g[:14])
        result.expected_check_char = expected
        if expected != g[14]:
            result.errors.append(f"Check digit mismatch (expected '{expected}', found '{g[14]}')")
    else:
        result.errors.append("GSTIN contains invalid characters")
    result.is_valid = not result.errors
    return result
