"""Company reference data: vendors, purchase orders, goods receipts, tax rates, users, config."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, utcnow
from app.db.types import Money, Quantity


class Vendor(TimestampMixin, Base):
    __tablename__ = "vendors"

    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_code: Mapped[str] = mapped_column(String(20), unique=True)
    legal_name: Mapped[str] = mapped_column(String(200))
    trade_name: Mapped[str | None] = mapped_column(String(200))
    aliases: Mapped[list[str]] = mapped_column(JSON, default=list)
    gstin: Mapped[str | None] = mapped_column(String(15), unique=True)
    pan: Mapped[str | None] = mapped_column(String(10))
    state_code: Mapped[str] = mapped_column(String(2))
    address: Mapped[str | None] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(30))
    # Bank details are stored masked only — full numbers never enter this system.
    bank_account_last4: Mapped[str | None] = mapped_column(String(4))
    bank_ifsc: Mapped[str | None] = mapped_column(String(11))
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | inactive | blocked
    status_reason: Mapped[str | None] = mapped_column(Text)
    approved_currency: Mapped[str] = mapped_column(String(3), default="INR")
    risk_level: Mapped[str] = mapped_column(String(10), default="low")  # low | medium | high
    payment_terms_days: Mapped[int | None] = mapped_column(Integer)

    purchase_orders: Mapped[list[PurchaseOrder]] = relationship(back_populates="vendor")


class PurchaseOrder(TimestampMixin, Base):
    __tablename__ = "purchase_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    po_number: Mapped[str] = mapped_column(String(40), unique=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"), index=True)
    po_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="open")  # open | closed | cancelled
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    taxable_total: Mapped[Decimal] = mapped_column(Money)
    payment_terms: Mapped[str | None] = mapped_column(String(100))
    place_of_supply: Mapped[str] = mapped_column(String(2))  # state code of delivery (buyer site)
    price_tolerance_pct: Mapped[Decimal | None] = mapped_column(Money)  # overrides global policy
    qty_tolerance_pct: Mapped[Decimal | None] = mapped_column(Money)
    notes: Mapped[str | None] = mapped_column(Text)

    vendor: Mapped[Vendor] = relationship(back_populates="purchase_orders")
    items: Mapped[list[PoItem]] = relationship(back_populates="po", order_by="PoItem.line_no", cascade="all, delete-orphan")
    receipts: Mapped[list[GoodsReceipt]] = relationship(back_populates="po", cascade="all, delete-orphan")


class PoItem(Base):
    __tablename__ = "po_items"
    __table_args__ = (UniqueConstraint("po_id", "line_no", name="uq_po_items_po_line"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id", ondelete="CASCADE"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    item_code: Mapped[str | None] = mapped_column(String(40), index=True)
    description: Mapped[str] = mapped_column(String(300))
    hsn_sac: Mapped[str | None] = mapped_column(String(10))
    quantity: Mapped[Decimal] = mapped_column(Quantity)
    uom: Mapped[str] = mapped_column(String(20), default="NOS")
    unit_price: Mapped[Decimal] = mapped_column(Money)
    gst_rate: Mapped[Decimal] = mapped_column(Money)

    po: Mapped[PurchaseOrder] = relationship(back_populates="items")


class GoodsReceipt(TimestampMixin, Base):
    __tablename__ = "goods_receipts"

    id: Mapped[int] = mapped_column(primary_key=True)
    grn_number: Mapped[str] = mapped_column(String(40), unique=True)
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id", ondelete="CASCADE"), index=True)
    receipt_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="received")  # received | partial | rejected
    received_by: Mapped[str | None] = mapped_column(String(100))
    notes: Mapped[str | None] = mapped_column(Text)

    po: Mapped[PurchaseOrder] = relationship(back_populates="receipts")
    items: Mapped[list[GoodsReceiptItem]] = relationship(back_populates="grn", cascade="all, delete-orphan")


class GoodsReceiptItem(Base):
    __tablename__ = "goods_receipt_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    grn_id: Mapped[int] = mapped_column(ForeignKey("goods_receipts.id", ondelete="CASCADE"), index=True)
    po_item_id: Mapped[int] = mapped_column(ForeignKey("po_items.id"), index=True)
    received_qty: Mapped[Decimal] = mapped_column(Quantity)
    accepted_qty: Mapped[Decimal] = mapped_column(Quantity)

    grn: Mapped[GoodsReceipt] = relationship(back_populates="items")
    po_item: Mapped[PoItem] = relationship()


class TaxReference(Base):
    __tablename__ = "tax_reference_data"
    __table_args__ = (
        UniqueConstraint("code", "effective_from", "dataset_version", name="uq_tax_ref_code_from_version"),
        Index("ix_tax_ref_code", "code"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(10))
    code_type: Mapped[str] = mapped_column(String(3))  # HSN | SAC
    description: Mapped[str] = mapped_column(String(300))
    gst_rate: Mapped[Decimal] = mapped_column(Money)
    cess_rate: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    effective_from: Mapped[date] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    dataset_version: Mapped[str] = mapped_column(String(40))
    source_note: Mapped[str | None] = mapped_column(Text)


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(60), unique=True)
    full_name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(20))  # admin | ap_clerk | reviewer | viewer
    approval_limit: Mapped[Decimal | None] = mapped_column(Money)
    api_token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class SystemConfiguration(Base):
    """Versioned business settings. A change inserts a new active version; old rows are kept."""

    __tablename__ = "system_configurations"
    __table_args__ = (
        UniqueConstraint("key", "version", name="uq_sysconfig_key_version"),
        Index("ix_sysconfig_key_active", "key", "is_active"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(100))
    value: Mapped[Any] = mapped_column(JSON)
    value_type: Mapped[str] = mapped_column(String(20))  # decimal | int | bool | str | list | dict
    category: Mapped[str] = mapped_column(String(40))
    description: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    changed_by: Mapped[str] = mapped_column(String(60), default="system")
    change_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
