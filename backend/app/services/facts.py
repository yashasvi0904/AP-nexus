"""InvoiceFacts — the typed view of an invoice that every validation stage works from.

Built from the persisted invoice (the system of record), plus extraction provenance where a check
needs to know *how* a value was read (e.g. a GSTIN from a digital text layer vs an OCR guess).
Stages never read the raw document again.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from app.models import Invoice


@dataclass
class LineFacts:
    line_no: int
    description: str | None
    hsn_sac: str | None
    quantity: Decimal | None
    uom: str | None
    unit_price: Decimal | None
    gst_rate: Decimal | None
    line_total: Decimal | None
    discount_amount: Decimal | None = None
    discount_pct: Decimal | None = None
    discount_per_unit: Decimal | None = None


@dataclass
class InvoiceFacts:
    invoice_id: int | None
    vendor_name: str | None
    vendor_gstin: str | None
    vendor_gstin_from_text_layer: bool
    buyer_gstin: str | None
    invoice_number: str | None
    invoice_date: date | None
    po_number: str | None
    currency: str | None
    place_of_supply: str | None
    subtotal: Decimal | None = None
    discount: Decimal | None = None
    freight: Decimal | None = None
    taxable_value: Decimal | None = None
    cgst: Decimal | None = None
    sgst: Decimal | None = None
    igst: Decimal | None = None
    other_tax: Decimal | None = None
    round_off: Decimal | None = None
    grand_total: Decimal | None = None
    lines: list[LineFacts] = field(default_factory=list)
    document_sha256: str | None = None


def from_invoice(inv: Invoice, fields: dict[str, Any] | None, document_sha256: str | None = None) -> InvoiceFacts:
    fields = fields or {}
    g = fields.get("vendor_gstin") or {}
    breakdown = g.get("confidence_breakdown") or {}
    return InvoiceFacts(
        invoice_id=inv.id, vendor_name=inv.vendor_name_extracted, vendor_gstin=inv.vendor_gstin_extracted,
        vendor_gstin_from_text_layer=(breakdown.get("text", 0) >= 0.999),
        buyer_gstin=inv.buyer_gstin_extracted, invoice_number=inv.invoice_number, invoice_date=inv.invoice_date,
        po_number=inv.po_number, currency=inv.currency, place_of_supply=inv.place_of_supply,
        subtotal=inv.subtotal, discount=inv.discount, freight=inv.freight, taxable_value=inv.taxable_value, cgst=inv.cgst,
        sgst=inv.sgst, igst=inv.igst, other_tax=inv.other_tax, round_off=inv.round_off, grand_total=inv.grand_total,
        lines=[LineFacts(i.line_no, i.description, i.hsn_sac, i.quantity, i.uom, i.unit_price, i.gst_rate, i.line_total,
                         i.discount, i.discount_pct, i.discount_per_unit)
               for i in inv.items],
        document_sha256=document_sha256,
    )
