"""Human-in-the-loop: exception memory, review tasks, reviewer actions, vendor communications."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, utcnow
from app.db.types import Money, Quantity


class ExceptionMemory(TimestampMixin, Base):
    """A past human resolution that may be reused — only inside its recorded scope."""

    __tablename__ = "exception_memory"
    __table_args__ = (Index("ix_exmem_lookup", "exception_type", "vendor_id", "item_code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    exception_type: Mapped[str] = mapped_column(String(40))  # PRICE_VARIANCE | BUNDLE_MAPPING | ...
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"))
    item_code: Mapped[str | None] = mapped_column(String(40))
    item_description: Mapped[str | None] = mapped_column(String(300))
    hsn_sac: Mapped[str | None] = mapped_column(String(10))
    po_number: Mapped[str | None] = mapped_column(String(40))  # PO where the exception first occurred
    source_invoice_ref: Mapped[str | None] = mapped_column(String(60))
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    original_values: Mapped[dict[str, Any]] = mapped_column(JSON)   # e.g. {"po_unit_price": "10000"}
    approved_values: Mapped[dict[str, Any]] = mapped_column(JSON)   # e.g. {"unit_price": "10500"}
    resolution: Mapped[str] = mapped_column(String(20))  # APPROVE | REJECT
    reason: Mapped[str] = mapped_column(Text)
    contract_reference: Mapped[str | None] = mapped_column(String(60))
    reviewer: Mapped[str] = mapped_column(String(60))
    approved_at: Mapped[datetime] = mapped_column(DateTime)
    valid_from: Mapped[date] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    reusable: Mapped[bool] = mapped_column(Boolean, default=False)
    # Explicit restrictions, e.g. {"max_unit_price": "10500", "any_po": true}
    scope: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(12), default="active")  # active | revoked
    # Optional caps on what the record may cover in total (enforced from the usage ledger, under a lock):
    max_quantity: Mapped[Decimal | None] = mapped_column(Quantity)          # total units across all invoices
    max_variance_value: Mapped[Decimal | None] = mapped_column(Money)       # total amount paid ABOVE the PO price
    # Derived from active ledger rows (unique invoice associations) — never incremented blindly.
    times_used: Mapped[int] = mapped_column(Integer, default=0)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_by: Mapped[str | None] = mapped_column(String(60))
    revoke_reason: Mapped[str | None] = mapped_column(Text)
    # Plain integer (no FK) to avoid a circular FK with human_reviews.memory_id.
    source_review_id: Mapped[int | None] = mapped_column(Integer, index=True)
    origin: Mapped[str] = mapped_column(String(20), default="review")  # review | seed


class ReviewTask(TimestampMixin, Base):
    __tablename__ = "review_tasks"
    __table_args__ = (Index("ix_review_status", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[int | None] = mapped_column(ForeignKey("invoice_documents.id"))
    task_type: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    required_actions: Mapped[list[str]] = mapped_column(JSON, default=list)
    reason_codes: Mapped[list[str]] = mapped_column(JSON, default=list)
    priority: Mapped[str] = mapped_column(String(10), default="medium")  # low | medium | high
    status: Mapped[str] = mapped_column(String(15), default="open")  # open | in_progress | resolved | cancelled
    assigned_to: Mapped[str | None] = mapped_column(String(60))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)


class HumanReview(Base):
    """Append-only record of a reviewer action. The original system result is kept alongside."""

    __tablename__ = "human_reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    review_task_id: Mapped[int | None] = mapped_column(ForeignKey("review_tasks.id"), index=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"), index=True)
    reviewer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(30))  # approve | reject | request_info | correct_fields
    reason: Mapped[str | None] = mapped_column(Text)
    field_corrections: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    system_status: Mapped[str | None] = mapped_column(String(20))
    system_codes: Mapped[list[str]] = mapped_column(JSON, default=list)
    final_status: Mapped[str | None] = mapped_column(String(20))
    memory_id: Mapped[int | None] = mapped_column(ForeignKey("exception_memory.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class VendorCommunication(TimestampMixin, Base):
    __tablename__ = "vendor_communications"

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[int | None] = mapped_column(ForeignKey("invoice_documents.id"))
    vendor_id: Mapped[int | None] = mapped_column(ForeignKey("vendors.id"))
    template: Mapped[str] = mapped_column(String(40))
    recipient: Mapped[str | None] = mapped_column(String(200))
    subject: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text)
    facts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # verified facts the draft was built from
    status: Mapped[str] = mapped_column(String(12), default="draft")  # draft | approved | sent | discarded
    created_by: Mapped[str] = mapped_column(String(60), default="system")
    approved_by: Mapped[str | None] = mapped_column(String(60))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)


class ExceptionMemoryUsage(TimestampMixin, Base):
    """Ledger: one row per (memory record, invoice, PO item) the record has resolved.

    Usage counts and cap utilisation are computed from ACTIVE rows only, so re-processing (superseded
    invoices → released), revocation (→ invalidated) and replacement by another record (→ replaced)
    never inflate them, while every row stays as history.
    """

    __tablename__ = "exception_memory_usages"
    __table_args__ = (UniqueConstraint("memory_id", "invoice_id", "po_item_id", name="uq_memusage_mem_inv_item"),
                      Index("ix_memusage_memory_status", "memory_id", "status"))

    id: Mapped[int] = mapped_column(primary_key=True)
    memory_id: Mapped[int] = mapped_column(ForeignKey("exception_memory.id"))
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"), index=True)
    check_id: Mapped[int | None] = mapped_column(Integer)
    po_item_id: Mapped[int] = mapped_column(Integer)
    quantity: Mapped[Decimal] = mapped_column(Quantity)
    unit_price: Mapped[Decimal] = mapped_column(Money)
    po_unit_price: Mapped[Decimal] = mapped_column(Money)
    variance_value: Mapped[Decimal] = mapped_column(Money)  # (unit_price − po_unit_price) × quantity
    # active | released (invoice superseded) | invalidated (record revoked) | replaced | final_flagged
    status: Mapped[str] = mapped_column(String(16), default="active")
    note: Mapped[str | None] = mapped_column(Text)
