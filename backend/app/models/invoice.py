"""Invoices, their lines, validation evidence, duplicate links and PO reconciliation."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, utcnow
from app.db.types import Money, Quantity


class Invoice(TimestampMixin, Base):
    __tablename__ = "invoices"
    __table_args__ = (
        Index("ix_invoices_vendor_invno", "vendor_id", "invoice_number_normalized"),
        Index("ix_invoices_status", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(String(30), unique=True)  # e.g. APN-2026-000042
    document_id: Mapped[int] = mapped_column(ForeignKey("invoice_documents.id"), index=True)
    job_id: Mapped[str | None] = mapped_column(String(36), index=True)
    page_start: Mapped[int] = mapped_column(Integer, default=1)
    page_end: Mapped[int] = mapped_column(Integer, default=1)

    vendor_id: Mapped[int | None] = mapped_column(ForeignKey("vendors.id"), index=True)
    vendor_name_extracted: Mapped[str | None] = mapped_column(String(200))
    vendor_gstin_extracted: Mapped[str | None] = mapped_column(String(20))
    buyer_gstin_extracted: Mapped[str | None] = mapped_column(String(20))

    invoice_number: Mapped[str | None] = mapped_column(String(60))
    invoice_number_normalized: Mapped[str | None] = mapped_column(String(60))
    invoice_date: Mapped[date | None] = mapped_column(Date)
    due_date: Mapped[date | None] = mapped_column(Date)
    po_number: Mapped[str | None] = mapped_column(String(40), index=True)
    currency: Mapped[str | None] = mapped_column(String(3))
    place_of_supply: Mapped[str | None] = mapped_column(String(2))
    payment_terms: Mapped[str | None] = mapped_column(String(100))

    subtotal: Mapped[Decimal | None] = mapped_column(Money)
    discount: Mapped[Decimal | None] = mapped_column(Money)
    freight: Mapped[Decimal | None] = mapped_column(Money)
    taxable_value: Mapped[Decimal | None] = mapped_column(Money)
    cgst: Mapped[Decimal | None] = mapped_column(Money)
    sgst: Mapped[Decimal | None] = mapped_column(Money)
    igst: Mapped[Decimal | None] = mapped_column(Money)
    other_tax: Mapped[Decimal | None] = mapped_column(Money)
    round_off: Mapped[Decimal | None] = mapped_column(Money)
    grand_total: Mapped[Decimal | None] = mapped_column(Money)

    extraction_confidence: Mapped[float | None] = mapped_column(Float)
    extraction_method: Mapped[str | None] = mapped_column(String(80))
    document_type: Mapped[str | None] = mapped_column(String(30))
    # Per-invoice stage states for the live run view (document-level stages are on the job).
    pipeline: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    # PROCESSING | APPROVED | PENDING | REJECTED | SUPERSEDED (replaced by a re-extraction)
    status: Mapped[str] = mapped_column(String(20), default="PROCESSING")
    status_reason: Mapped[str | None] = mapped_column(Text)
    decision_codes: Mapped[list[str]] = mapped_column(JSON, default=list)
    decision_report: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    explanation: Mapped[str | None] = mapped_column(Text)
    recommended_action: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_by: Mapped[str | None] = mapped_column(String(60))  # "system" or reviewer username
    processing_ms: Mapped[int | None] = mapped_column(Integer)

    duplicate_of_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id"))
    # Unique when set: "<vendor_id>|<normalised invoice no>|<fiscal year>". Only non-duplicate
    # invoices get a key, so a duplicate submission can never become a second payable record.
    payable_key: Mapped[str | None] = mapped_column(String(120), unique=True)
    assigned_reviewer: Mapped[str | None] = mapped_column(String(60))

    items: Mapped[list[InvoiceItem]] = relationship(back_populates="invoice", order_by="InvoiceItem.line_no", cascade="all, delete-orphan")
    checks: Mapped[list[InvoiceCheck]] = relationship(back_populates="invoice", cascade="all, delete-orphan")


class InvoiceItem(Base):
    __tablename__ = "invoice_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    item_code: Mapped[str | None] = mapped_column(String(40))
    description: Mapped[str | None] = mapped_column(String(300))
    hsn_sac: Mapped[str | None] = mapped_column(String(10))
    quantity: Mapped[Decimal | None] = mapped_column(Quantity)
    uom: Mapped[str | None] = mapped_column(String(20))
    unit_price: Mapped[Decimal | None] = mapped_column(Money)  # as printed (before any line discount)
    # Line discount as printed — at most one form is normally present:
    discount: Mapped[Decimal | None] = mapped_column(Money)            # absolute amount for the whole line
    discount_pct: Mapped[Decimal | None] = mapped_column(Money)        # percentage off the unit price
    discount_per_unit: Mapped[Decimal | None] = mapped_column(Money)   # fixed amount off each unit
    gst_rate: Mapped[Decimal | None] = mapped_column(Money)
    tax_amount: Mapped[Decimal | None] = mapped_column(Money)
    line_total: Mapped[Decimal | None] = mapped_column(Money)
    matched_po_item_id: Mapped[int | None] = mapped_column(ForeignKey("po_items.id"))
    match_method: Mapped[str | None] = mapped_column(String(30))  # item_code | description | bundle_llm | reviewer
    match_confidence: Mapped[float | None] = mapped_column(Float)

    invoice: Mapped[Invoice] = relationship(back_populates="items")


class InvoiceCheck(Base):
    """One evidence row per validation. The decision and its explanation are built from these."""

    __tablename__ = "invoice_checks"
    __table_args__ = (Index("ix_checks_invoice_run", "invoice_id", "run_no"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"))
    run_no: Mapped[int] = mapped_column(Integer, default=1)
    stage: Mapped[str] = mapped_column(String(40))
    check_code: Mapped[str] = mapped_column(String(60))  # what was checked, e.g. VENDOR_STATUS
    # what was found when the check did not pass, e.g. VENDOR_BLOCKED — the decision engine acts on these
    finding_code: Mapped[str | None] = mapped_column(String(60), index=True)
    result: Mapped[str] = mapped_column(String(12))  # pass | fail | warn | uncertain | skipped
    # Set when a finding is later resolved WITHOUT rewriting the original evidence, e.g. "memory:1"
    # (exception memory) or "review:<id>" (human review, Phase 6). The original result stays as recorded.
    resolved_by: Mapped[str | None] = mapped_column(String(40))
    severity: Mapped[str] = mapped_column(String(10), default="info")  # info | low | medium | high | critical
    message: Mapped[str] = mapped_column(Text)
    expected: Mapped[Any | None] = mapped_column(JSON)
    actual: Mapped[Any | None] = mapped_column(JSON)
    evidence: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    invoice: Mapped[Invoice] = relationship(back_populates="checks")


class DuplicateMatch(Base):
    __tablename__ = "duplicate_matches"

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"), index=True)
    matched_invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    classification: Mapped[str] = mapped_column(String(12))  # confirmed | probable
    score: Mapped[float] = mapped_column(Float)
    signals: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ReconciliationResult(Base):
    __tablename__ = "reconciliation_results"

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"), index=True)
    run_no: Mapped[int] = mapped_column(Integer, default=1)
    po_id: Mapped[int | None] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    grn_ids: Mapped[list[int]] = mapped_column(JSON, default=list)
    po_identification: Mapped[str | None] = mapped_column(String(20))  # explicit | implied | reviewer | none
    match_type: Mapped[str | None] = mapped_column(String(20))  # one_to_one | split | partial | bundled
    status: Mapped[str] = mapped_column(String(20))  # matched | within_tolerance | discrepancy | unmatched | ambiguous
    po_value: Mapped[Decimal | None] = mapped_column(Money)
    previously_allocated: Mapped[Decimal | None] = mapped_column(Money)
    this_invoice_amount: Mapped[Decimal | None] = mapped_column(Money)
    remaining_after: Mapped[Decimal | None] = mapped_column(Money)
    line_comparisons: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    mapping_confidence: Mapped[float | None] = mapped_column(Float)
    summary: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PoAllocation(TimestampMixin, Base):
    """How much of a PO an invoice consumes. Unique per invoice → never counted twice."""

    __tablename__ = "po_allocations"

    id: Mapped[int] = mapped_column(primary_key=True)
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"), unique=True)
    amount: Mapped[Decimal] = mapped_column(Money)
    line_quantities: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)  # po_item_id -> qty (decimal str)
    status: Mapped[str] = mapped_column(String(12))  # reserved | committed | released
    note: Mapped[str | None] = mapped_column(Text)
