"""Structured extraction output — the contract between Document Intelligence and everything after it."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

HEADER_FIELDS: tuple[str, ...] = (
    "vendor_name", "vendor_gstin", "vendor_address", "buyer_name", "buyer_gstin",
    "invoice_number", "invoice_date", "due_date", "po_number", "currency", "place_of_supply", "payment_terms",
    "subtotal", "discount", "freight", "taxable_value", "cgst", "sgst", "igst", "other_tax", "round_off", "grand_total",
)
AMOUNT_FIELDS = {"subtotal", "discount", "freight", "taxable_value", "cgst", "sgst", "igst", "other_tax", "round_off", "grand_total"}
DATE_FIELDS = {"invoice_date", "due_date"}

FIELD_LABELS = {
    "vendor_name": "Vendor name", "vendor_gstin": "Vendor GSTIN", "vendor_address": "Vendor address",
    "buyer_name": "Buyer name", "buyer_gstin": "Buyer GSTIN", "invoice_number": "Invoice number",
    "invoice_date": "Invoice date", "due_date": "Due date", "po_number": "PO reference", "currency": "Currency",
    "place_of_supply": "Place of supply", "payment_terms": "Payment terms", "subtotal": "Subtotal",
    "discount": "Discount", "freight": "Freight / charges", "taxable_value": "Taxable value", "cgst": "CGST",
    "sgst": "SGST", "igst": "IGST", "other_tax": "Other tax", "round_off": "Round off", "grand_total": "Grand total",
}

FieldStatus = Literal["found", "absent", "unreadable", "ungrounded", "invalid"]


class FieldValue(BaseModel):
    """One extracted field with provenance.

    status:
      found      — value present and grounded in the document text
      absent     — the document does not contain this field (no label, no value)
      unreadable — a label is present but its value could not be read reliably (OCR failure)
      ungrounded — a model proposed a value that does not appear in the document → discarded
      invalid    — text found but it does not parse as the expected type (e.g. a bad date)
    """

    value: Any | None = None
    raw: str | None = None
    status: FieldStatus = "absent"
    confidence: float = 0.0
    page: int | None = None
    evidence: str | None = None
    bbox: list[float] | None = None
    method: str | None = None
    confidence_breakdown: dict[str, float] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    verified_by: str | None = None


class LineItem(BaseModel):
    line_no: int
    description: str | None = None
    item_code: str | None = None
    hsn_sac: str | None = None
    quantity: str | None = None
    uom: str | None = None
    unit_price: str | None = None
    discount_raw: str | None = None          # as printed, e.g. "10%", "Rs 5/unit", "1,000.00"
    discount_amount: str | None = None       # parsed: absolute line discount
    discount_pct: str | None = None          # parsed: percentage
    discount_per_unit: str | None = None     # parsed: per-unit amount
    gst_rate: str | None = None
    line_total: str | None = None
    evidence: str | None = None
    page: int | None = None
    confidence: float = 0.0


class ExtractedInvoice(BaseModel):
    page_start: int
    page_end: int
    document_type: str = "invoice"
    fields: dict[str, FieldValue]
    line_items: list[LineItem] = Field(default_factory=list)
    method: str  # e.g. "llm:groq/openai/gpt-oss-120b" | "offline_parser"
    llm_attempts: list[dict[str, Any]] = Field(default_factory=list)
    overall_confidence: float = 0.0
    warnings: list[str] = Field(default_factory=list)

    def value(self, name: str) -> Any:
        f = self.fields.get(name)
        return f.value if f and f.status == "found" else None
