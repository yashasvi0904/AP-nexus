"""API response/request schemas. Decimals serialise as JSON strings (exact)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- Documents & jobs -------------------------------------------------------------------
class DocumentOut(ORM):
    id: int
    original_filename: str
    safe_filename: str
    sha256: str
    file_size: int
    declared_mime: str | None
    detected_type: str | None
    page_count: int | None
    has_text_layer: bool | None
    source: str
    uploaded_by: str | None
    uploaded_at: datetime
    validation_status: str
    validation_code: str | None
    validation_reason: str | None
    corrective_action: str | None
    validation_details: dict[str, Any]
    first_seen_document_id: int | None


class StageState(BaseModel):
    key: str
    label: str
    status: str
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: int | None = None
    summary: str | None = None


class JobOut(ORM):
    id: str
    document_id: int
    status: str
    current_stage: str | None
    stages: list[StageState]
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class UploadResult(BaseModel):
    filename: str
    accepted: bool
    document: DocumentOut
    job: JobOut
    warnings: list[str] = Field(default_factory=list)


class BulkUploadResult(BaseModel):
    total: int
    accepted: int
    rejected: int
    results: list[UploadResult]


# --- Invoices (queue) -------------------------------------------------------------------
class InvoiceListItem(ORM):
    id: int
    public_id: str
    document_id: int
    vendor_id: int | None
    vendor_name_extracted: str | None
    invoice_number: str | None
    invoice_date: date | None
    po_number: str | None
    currency: str | None
    grand_total: Decimal | None
    status: str
    decision_codes: list[str]
    assigned_reviewer: str | None
    created_at: datetime
    is_demo: bool = False  # document was loaded by the demo seeder (source="demo")


class Page(BaseModel):
    total: int
    items: list[Any]


# --- Master data ------------------------------------------------------------------------
class VendorOut(ORM):
    id: int
    vendor_code: str
    legal_name: str
    trade_name: str | None
    aliases: list[str]
    gstin: str | None
    pan: str | None
    state_code: str
    address: str | None
    email: str | None
    bank_account_masked: str | None = None
    status: str
    status_reason: str | None
    approved_currency: str
    risk_level: str
    payment_terms_days: int | None


class PoItemOut(ORM):
    id: int
    line_no: int
    item_code: str | None
    description: str
    hsn_sac: str | None
    quantity: Decimal
    uom: str
    unit_price: Decimal
    gst_rate: Decimal


class GrnItemOut(ORM):
    id: int
    po_item_id: int
    received_qty: Decimal
    accepted_qty: Decimal


class GrnOut(ORM):
    id: int
    grn_number: str
    receipt_date: date
    status: str
    received_by: str | None
    notes: str | None
    items: list[GrnItemOut]


class PoOut(ORM):
    id: int
    po_number: str
    vendor_id: int
    vendor_code: str | None = None
    vendor_name: str | None = None
    po_date: date
    status: str
    currency: str
    taxable_total: Decimal
    payment_terms: str | None
    place_of_supply: str
    price_tolerance_pct: Decimal | None
    notes: str | None
    items: list[PoItemOut]
    receipts: list[GrnOut] = Field(default_factory=list)


class TaxRefOut(ORM):
    id: int
    code: str
    code_type: str
    description: str
    gst_rate: Decimal
    cess_rate: Decimal
    effective_from: date
    effective_to: date | None
    dataset_version: str
    source_note: str | None


class ExceptionMemoryOut(ORM):
    id: int
    exception_type: str
    vendor_id: int
    item_code: str | None
    item_description: str | None
    hsn_sac: str | None
    po_number: str | None
    source_invoice_ref: str | None
    currency: str
    original_values: dict[str, Any]
    approved_values: dict[str, Any]
    resolution: str
    reason: str
    contract_reference: str | None
    reviewer: str
    approved_at: datetime
    valid_from: date
    valid_to: date | None
    reusable: bool
    scope: dict[str, Any]
    status: str
    times_used: int
    last_used_at: datetime | None
    origin: str
    label: str | None = None  # EXM-0001
    max_quantity: Decimal | None = None
    max_variance_value: Decimal | None = None
    revoked_at: datetime | None = None
    revoked_by: str | None = None
    revoke_reason: str | None = None
    utilisation: dict[str, Any] | None = None


# --- Config & audit ----------------------------------------------------------------------
class ConfigOut(ORM):
    key: str
    value: Any
    value_type: str
    category: str
    description: str
    version: int
    changed_by: str
    change_reason: str | None
    created_at: datetime


class ConfigUpdate(BaseModel):
    value: Any
    reason: str = Field(min_length=3, max_length=500)


class AuditOut(ORM):
    id: int
    invoice_id: int | None
    document_id: int | None
    job_id: str | None
    event_type: str
    stage: str | None
    actor: str
    message: str
    data: dict[str, Any] | None
    created_at: datetime


class UserOut(ORM):
    id: int
    username: str
    full_name: str
    role: str
    approval_limit: Decimal | None
