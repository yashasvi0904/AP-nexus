"""Versioned business configuration.

`CONFIG_DEFINITIONS` is the single place that declares every business setting, its type,
bounds and default. The database holds the *current* value; every change inserts a new
version (old versions are kept) and writes an audit event.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import SystemConfiguration
from app.services import audit


@dataclass(frozen=True)
class ConfigDef:
    key: str
    type: str  # decimal | int | bool | str | list
    default: Any
    category: str
    description: str
    min: Decimal | None = None
    max: Decimal | None = None
    choices: tuple[str, ...] | None = None
    tags: tuple[str, ...] = field(default_factory=tuple)


CONFIG_DEFINITIONS: dict[str, ConfigDef] = {
    d.key: d
    for d in [
        # --- Extraction & quality ---
        ConfigDef("extraction.critical_fields", "list", ["vendor_gstin", "invoice_number", "invoice_date", "grand_total"],
                  "extraction", "Fields that must be present and reliable before any matching is attempted."),
        ConfigDef("extraction.critical_field_min_confidence", "decimal", "0.85", "extraction",
                  "Minimum confidence for a critical field. Below this the invoice goes to human review.",
                  min=Decimal("0"), max=Decimal("1")),
        ConfigDef("extraction.field_min_confidence", "decimal", "0.60", "extraction",
                  "Minimum confidence for non-critical fields (below → flagged as uncertain).",
                  min=Decimal("0"), max=Decimal("1")),
        ConfigDef("ocr.max_attempts", "int", 4, "extraction",
                  "Upper bound on OCR/recovery attempts per document (prevents uncontrolled reprocessing).",
                  min=Decimal("1"), max=Decimal("8")),
        ConfigDef("quality.min_blur_score", "decimal", "80", "extraction",
                  "Variance-of-Laplacian below which a page is considered blurry.", min=Decimal("0")),
        ConfigDef("quality.min_dpi", "int", 150, "extraction", "Effective DPI below which pages are upscaled before OCR.",
                  min=Decimal("50"), max=Decimal("600")),
        ConfigDef("quality.min_text_quality", "decimal", "0.55", "extraction",
                  "Minimum text-quality score (0-1) for extracted text to be considered readable.",
                  min=Decimal("0"), max=Decimal("1")),
        # --- Tolerances ---
        ConfigDef("tolerance.price_pct", "decimal", "2.0", "tolerance",
                  "Allowed unit-price variance vs PO (%) when the PO has no override.", min=Decimal("0"), max=Decimal("50")),
        ConfigDef("tolerance.quantity_pct", "decimal", "0.0", "tolerance",
                  "Allowed quantity variance vs PO/GRN (%).", min=Decimal("0"), max=Decimal("50")),
        ConfigDef("tolerance.rounding_abs", "decimal", "1.00", "tolerance",
                  "Absolute rounding tolerance (₹) for arithmetic and totals.", min=Decimal("0"), max=Decimal("100")),
        ConfigDef("tolerance.tax_rounding_abs", "decimal", "1.00", "tolerance",
                  "Absolute rounding tolerance (₹) for each tax component.", min=Decimal("0"), max=Decimal("100")),
        # --- PO / GRN policy ---
        ConfigDef("po.overbilling_action", "str", "pending", "po_policy",
                  "What to do when cumulative billing exceeds the PO.", choices=("pending", "reject")),
        ConfigDef("po.bill_only_received", "bool", True, "po_policy",
                  "Billed quantity must not exceed received (GRN) quantity; excess goes to review."),
        ConfigDef("po.allow_implied_po", "bool", True, "po_policy",
                  "If the PO reference is missing, allow matching to a vendor's single strongly-matching open PO (flagged)."),
        ConfigDef("po.line_match_min_score", "decimal", "0.60", "po_policy",
                  "Minimum similarity (item code / description / HSN) to match an invoice line to a PO line.",
                  min=Decimal("0.3"), max=Decimal("1")),
        # --- Duplicates ---
        ConfigDef("duplicate.probable_threshold", "decimal", "0.65", "duplicates",
                  "Similarity score at/above which an invoice is a probable duplicate (→ review).",
                  min=Decimal("0"), max=Decimal("1")),
        ConfigDef("duplicate.lookback_days", "int", 540, "duplicates", "How far back to search for duplicates.",
                  min=Decimal("30"), max=Decimal("3650")),
        # --- Approval policy ---
        ConfigDef("approval.auto_approve_limit", "decimal", "500000", "approval",
                  "Invoices with grand total above this (₹) always need a human approver, even if all checks pass.",
                  min=Decimal("0")),
        ConfigDef("approval.require_review_for_bundles", "bool", False, "approval",
                  "Force human review for every bundled-line mapping, even when it verifies deterministically."),
        # --- Exception memory ---
        ConfigDef("memory.enabled", "bool", True, "memory", "Use past human resolutions when evaluating discrepancies."),
        ConfigDef("memory.auto_apply", "bool", True, "memory",
                  "Automatically apply an eligible, in-scope resolution (otherwise only suggest it to the reviewer)."),
        ConfigDef("memory.default_validity_days", "int", 180, "memory",
                  "Default validity of a new reusable resolution if the reviewer gives no end date.",
                  min=Decimal("1"), max=Decimal("730")),
        ConfigDef("memory.eligible_exception_types", "list", ["PRICE_VARIANCE"], "memory",
                  "Exception types memory may resolve (implemented: PRICE_VARIANCE). Hard controls — duplicates, vendor, "
                  "GST, quantity above PO/GRN, overbilling — are never eligible, whatever this list says."),
        # --- Compliance ---
        ConfigDef("vendor.name_min_similarity", "decimal", "0.80", "compliance",
                  "Minimum similarity between the invoice's vendor name and the vendor master (else flagged).",
                  min=Decimal("0"), max=Decimal("1")),
        ConfigDef("gst.registry_mode", "str", "simulated", "compliance",
                  "GST active-status source. 'simulated' = local reference list (labelled in results); 'disabled' = always unverified.",
                  choices=("simulated", "disabled")),
    ]
}

# Exception types memory must never resolve, regardless of configuration.
NEVER_MEMORY_ELIGIBLE = {
    "DUPLICATE_CONFIRMED", "DUPLICATE_PROBABLE", "VENDOR_BLOCKED", "VENDOR_UNKNOWN", "VENDOR_INACTIVE",
    "VENDOR_NAME_GSTIN_CONFLICT", "GSTIN_INVALID", "GSTIN_POSSIBLE_MISREAD", "GST_REGISTRATION_INACTIVE",
    "GST_VERIFICATION_UNAVAILABLE", "TAX_TYPE_MISMATCH", "TAX_AMOUNT_MISMATCH", "GST_RATE_MISMATCH",
    "BILLED_TO_WRONG_ENTITY", "QTY_OVER_RECEIVED", "QTY_OVER_PO", "PO_OVERBILLED", "GRN_NOT_FOUND",
    "PO_NOT_FOUND", "PO_VENDOR_MISMATCH", "PO_CLOSED", "PO_CANCELLED", "LINE_ARITHMETIC_MISMATCH", "TOTAL_MISMATCH",
}


class ConfigError(ValueError):
    pass


def coerce(defn: ConfigDef, value: Any) -> Any:
    """Validate and convert a value to its declared type. Decimals are stored as strings."""
    t = defn.type
    if t == "decimal":
        if isinstance(value, float):
            value = repr(value)
        try:
            d = Decimal(str(value))
        except InvalidOperation as exc:
            raise ConfigError(f"{defn.key}: '{value}' is not a number") from exc
        if defn.min is not None and d < defn.min:
            raise ConfigError(f"{defn.key}: must be ≥ {defn.min}")
        if defn.max is not None and d > defn.max:
            raise ConfigError(f"{defn.key}: must be ≤ {defn.max}")
        return str(d)
    if t == "int":
        try:
            i = int(value)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{defn.key}: '{value}' is not an integer") from exc
        if defn.min is not None and i < defn.min:
            raise ConfigError(f"{defn.key}: must be ≥ {defn.min}")
        if defn.max is not None and i > defn.max:
            raise ConfigError(f"{defn.key}: must be ≤ {defn.max}")
        return i
    if t == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in {"true", "false"}:
            return value.lower() == "true"
        raise ConfigError(f"{defn.key}: expected true/false")
    if t == "str":
        s = str(value)
        if defn.choices and s not in defn.choices:
            raise ConfigError(f"{defn.key}: must be one of {', '.join(defn.choices)}")
        return s
    if t == "list":
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError(f"{defn.key}: expected a list of strings")
        return value
    raise ConfigError(f"{defn.key}: unknown type {t}")


def _typed(defn: ConfigDef, stored: Any) -> Any:
    return Decimal(str(stored)) if defn.type == "decimal" else stored


def seed_defaults(db: Session) -> int:
    """Insert version 1 for any setting that has no row yet. Returns number inserted."""
    existing = set(db.scalars(select(SystemConfiguration.key).distinct()))
    added = 0
    for defn in CONFIG_DEFINITIONS.values():
        if defn.key in existing:
            continue
        db.add(SystemConfiguration(
            key=defn.key, value=coerce(defn, defn.default), value_type=defn.type, category=defn.category,
            description=defn.description, version=1, is_active=True, changed_by="system", change_reason="initial default",
        ))
        added += 1
    return added


def get(db: Session, key: str) -> Any:
    defn = CONFIG_DEFINITIONS.get(key)
    if defn is None:
        raise KeyError(f"Unknown configuration key '{key}'")
    row = db.scalar(select(SystemConfiguration).where(SystemConfiguration.key == key, SystemConfiguration.is_active.is_(True)))
    return _typed(defn, row.value if row else coerce(defn, defn.default))


def snapshot(db: Session) -> dict[str, Any]:
    """All active settings, typed. Stored on each run so a decision can be replayed later."""
    rows = {r.key: r for r in db.scalars(select(SystemConfiguration).where(SystemConfiguration.is_active.is_(True)))}
    out: dict[str, Any] = {}
    for key, defn in CONFIG_DEFINITIONS.items():
        stored = rows[key].value if key in rows else coerce(defn, defn.default)
        out[key] = _typed(defn, stored)
    return out


def list_active(db: Session) -> list[SystemConfiguration]:
    return list(db.scalars(select(SystemConfiguration).where(SystemConfiguration.is_active.is_(True)).order_by(SystemConfiguration.category, SystemConfiguration.key)))


def history(db: Session, key: str) -> list[SystemConfiguration]:
    return list(db.scalars(select(SystemConfiguration).where(SystemConfiguration.key == key).order_by(SystemConfiguration.version.desc())))


def set_value(db: Session, key: str, value: Any, *, changed_by: str, reason: str | None) -> SystemConfiguration:
    defn = CONFIG_DEFINITIONS.get(key)
    if defn is None:
        raise ConfigError(f"Unknown configuration key '{key}'")
    new_value = coerce(defn, value)
    current = db.scalar(select(SystemConfiguration).where(SystemConfiguration.key == key, SystemConfiguration.is_active.is_(True)))
    old_value = current.value if current else None
    if current is not None and current.value == new_value:
        return current
    version = (current.version + 1) if current else 1
    if current is not None:
        current.is_active = False
    row = SystemConfiguration(
        key=key, value=new_value, value_type=defn.type, category=defn.category, description=defn.description,
        version=version, is_active=True, changed_by=changed_by, change_reason=reason,
    )
    db.add(row)
    audit.record(db, "config_changed", f"Setting '{key}' changed from {old_value!r} to {new_value!r} (v{version})",
                 actor=changed_by, data={"key": key, "old": old_value, "new": new_value, "version": version, "reason": reason})
    return row
