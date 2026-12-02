"""Admin-only creation and CSV import for company master data."""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.security import require_roles
from app.db.session import get_write_db
from app.models import (
    GoodsReceipt,
    GoodsReceiptItem,
    Invoice,
    PoItem,
    PurchaseOrder,
    User,
    Vendor,
)
from app.services.audit import record
from app.utils.gstin import STATE_CODES, validate_gstin

router = APIRouter()
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_ROWS = 10000


class OnboardLine(BaseModel):
    line_no: int = Field(ge=1)
    item_code: str | None = Field(default=None, max_length=40)
    description: str = Field(min_length=1, max_length=300)
    hsn_sac: str | None = Field(default=None, max_length=10)
    quantity: Decimal = Field(gt=0)
    uom: str = Field(min_length=1, max_length=20)
    unit_price: Decimal = Field(ge=0)
    gst_rate: Decimal = Field(ge=0, le=100)


class OnboardRequest(BaseModel):
    vendor_code: str = Field(min_length=1, max_length=20)
    legal_name: str = Field(min_length=1, max_length=200)
    trade_name: str | None = Field(default=None, max_length=200)
    gstin: str = Field(min_length=15, max_length=15)
    state_code: str = Field(pattern=r"^[0-9]{2}$")
    email: str | None = Field(default=None, max_length=200)
    po_number: str = Field(min_length=1, max_length=40)
    po_date: date
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$")
    taxable_total: Decimal = Field(gt=0)
    place_of_supply: str = Field(pattern=r"^[0-9]{2}$")
    payment_terms: str | None = Field(default=None, max_length=100)
    items: list[OnboardLine] = Field(min_length=1, max_length=500)


def _csv_rows(upload: UploadFile | None, required: set[str], label: str) -> list[dict[str, str]]:
    if upload is None:
        return []
    raw = upload.file.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, f"{label} CSV exceeds 5 MB")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{label} CSV must be UTF-8 encoded") from exc
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{label} CSV is empty or has no header")
    headers = [h.strip().lower() for h in reader.fieldnames]
    if len(headers) != len(set(headers)):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{label} CSV has duplicate column names")
    missing = sorted(required - set(headers))
    if missing:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{label} CSV is missing columns: {', '.join(missing)}")
    rows = []
    for row_no, raw_row in enumerate(reader, start=2):
        if row_no > MAX_ROWS + 1:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{label} CSV exceeds {MAX_ROWS} rows")
        if None in raw_row:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{label} CSV row {row_no} has more values than headers")
        row = {str(k).strip().lower(): (v or "").strip() for k, v in raw_row.items() if k is not None}
        if not any(row.values()):
            continue
        rows.append({"_row": str(row_no), **row})
    if not rows:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{label} CSV contains no data rows")
    return rows


def _required(row: dict[str, str], key: str, label: str) -> str:
    value = row.get(key, "").strip()
    if not value:
        raise ValueError(f"{label} is required")
    return value


def _decimal(row: dict[str, str], key: str, label: str, *, minimum: Decimal | None = None,
             maximum: Decimal | None = None) -> Decimal:
    try:
        value = Decimal(_required(row, key, label))
    except InvalidOperation as exc:
        raise ValueError(f"{label} must be a number") from exc
    if not value.is_finite() or (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        bounds = f" between {minimum} and {maximum}" if maximum is not None else f" at least {minimum}" if minimum is not None else ""
        raise ValueError(f"{label} must be{bounds}")
    return value


def _integer(row: dict[str, str], key: str, label: str, *, minimum: int = 1) -> int:
    try:
        value = int(_required(row, key, label))
    except ValueError as exc:
        raise ValueError(f"{label} must be a whole number") from exc
    if value < minimum:
        raise ValueError(f"{label} must be at least {minimum}")
    return value


def _date(row: dict[str, str], key: str, label: str) -> date:
    try:
        return date.fromisoformat(_required(row, key, label))
    except ValueError as exc:
        raise ValueError(f"{label} must use YYYY-MM-DD") from exc


def _headers_match(rows: list[dict[str, str]], keys: tuple[str, ...], defaults: dict[str, str]) -> bool:
    first = rows[0]
    return all(
        (row.get(key, "") or defaults.get(key, "")) == (first.get(key, "") or defaults.get(key, ""))
        for row in rows for key in keys
    )


def _row_error(label: str, row: dict[str, str], exc: Exception) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{label} CSV row {row['_row']}: {exc}")


def _validate_gstin(gstin: str, state_code: str) -> tuple[str, str | None]:
    if state_code not in STATE_CODES:
        raise ValueError(f"Unknown state code {state_code}")
    checked = validate_gstin(gstin)
    if not checked.is_valid:
        raise ValueError("GSTIN is invalid: " + "; ".join(checked.errors))
    if checked.state_code != state_code:
        raise ValueError(f"GSTIN state {checked.state_code} does not match state_code {state_code}")
    return checked.normalized or gstin, checked.pan


def _validate_state_code(state_code: str, label: str) -> None:
    if state_code not in STATE_CODES:
        raise ValueError(f"{label} must be a recognised two-digit state code")


@router.post("/master-data/onboard/{invoice_id}", tags=["master data"], status_code=201)
def onboard_from_invoice(
    invoice_id: int,
    body: OnboardRequest,
    db: Session = Depends(get_write_db),
    user: User = Depends(require_roles("admin")),
) -> dict[str, Any]:
    invoice = db.get(Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
    if invoice.vendor_id is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Invoice already has a matched vendor; import a PO for that vendor instead")
    if not body.vendor_code.strip() or not body.legal_name.strip() or not body.po_number.strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Vendor code, legal name and PO number must not be blank")
    line_numbers = [item.line_no for item in body.items]
    if len(line_numbers) != len(set(line_numbers)) or any(not item.description.strip() or not item.uom.strip() for item in body.items):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "PO lines must have unique line numbers, descriptions and units")
    gstin = body.gstin.strip().upper()
    try:
        _validate_state_code(body.place_of_supply, "place_of_supply")
        normalized_gstin, pan = _validate_gstin(gstin, body.state_code)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    if db.scalar(select(Vendor.id).where(Vendor.vendor_code == body.vendor_code.strip())):
        raise HTTPException(status.HTTP_409_CONFLICT, "Vendor code already exists")
    if db.scalar(select(Vendor.id).where(Vendor.gstin == normalized_gstin)):
        raise HTTPException(status.HTTP_409_CONFLICT, "GSTIN already belongs to a vendor")
    if db.scalar(select(PurchaseOrder.id).where(PurchaseOrder.po_number == body.po_number.strip())):
        raise HTTPException(status.HTTP_409_CONFLICT, "PO number already exists")

    vendor = Vendor(
        vendor_code=body.vendor_code.strip(), legal_name=body.legal_name.strip(),
        trade_name=body.trade_name.strip() if body.trade_name else None, aliases=[],
        gstin=normalized_gstin, pan=pan, state_code=body.state_code,
        email=body.email.strip() if body.email else None, status="active",
        approved_currency=body.currency, risk_level="low",
    )
    po = PurchaseOrder(
        po_number=body.po_number.strip(), vendor=vendor, po_date=body.po_date,
        status="open", currency=body.currency, taxable_total=body.taxable_total,
        payment_terms=body.payment_terms, place_of_supply=body.place_of_supply,
    )
    for item in body.items:
        po.items.append(PoItem(
            line_no=item.line_no, item_code=item.item_code, description=item.description.strip(),
            hsn_sac=item.hsn_sac, quantity=item.quantity, uom=item.uom.strip(),
            unit_price=item.unit_price, gst_rate=item.gst_rate,
        ))
    db.add(po)
    db.flush()
    record(db, "master_data_onboarded", f"Created vendor {vendor.vendor_code} and PO {po.po_number} from invoice {invoice.public_id}",
           invoice_id=invoice.id, actor=user.username,
           data={"vendor_id": vendor.id, "po_id": po.id, "item_count": len(po.items), "receipt_created": False})
    db.commit()
    return {"vendor_id": vendor.id, "vendor_code": vendor.vendor_code, "po_id": po.id, "po_number": po.po_number,
            "receipt_created": False, "message": "Vendor and PO created. No goods receipt was created. Import the actual receipt, then re-process this invoice to run matching again."}


@router.post("/master-data/import", tags=["master data"])
def import_master_data(
    vendors_file: UploadFile | None = File(default=None),
    purchase_orders_file: UploadFile | None = File(default=None),
    goods_receipts_file: UploadFile | None = File(default=None),
    db: Session = Depends(get_write_db),
    user: User = Depends(require_roles("admin")),
) -> dict[str, Any]:
    vendor_rows = _csv_rows(vendors_file, {"vendor_code", "legal_name", "state_code"}, "Vendor")
    po_rows = _csv_rows(purchase_orders_file, {
        "po_number", "vendor_code", "po_date", "taxable_total", "place_of_supply",
        "line_no", "description", "quantity", "uom", "unit_price", "gst_rate",
    }, "Purchase order")
    grn_rows = _csv_rows(goods_receipts_file, {
        "po_number", "grn_number", "receipt_date", "line_no", "received_qty", "accepted_qty",
    }, "Goods receipt")
    if not (vendor_rows or po_rows or grn_rows):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Select at least one CSV file to import")

    counts = {"vendors": 0, "purchase_orders": 0, "po_lines": 0, "goods_receipts": 0, "receipt_lines": 0}
    vendor_codes: set[str] = set()
    for row in vendor_rows:
        try:
            code = _required(row, "vendor_code", "vendor_code")
            name = _required(row, "legal_name", "legal_name")
            state = _required(row, "state_code", "state_code")
            if len(code) > 20 or len(name) > 200 or len(state) != 2 or not state.isdigit():
                raise ValueError("vendor_code, legal_name, or state_code has an invalid length or format")
            _validate_state_code(state, "state_code")
            if len(row.get("trade_name", "")) > 200 or len(row.get("email", "")) > 200 or len(row.get("phone", "")) > 30 or len(row.get("address", "")) > 2000:
                raise ValueError("vendor contact or address field exceeds the supported field length")
            if code in vendor_codes or db.scalar(select(Vendor.id).where(Vendor.vendor_code == code)):
                raise ValueError(f"vendor_code {code} already exists")
            vendor_codes.add(code)
            raw_gstin = row.get("gstin") or None
            pan = None
            if raw_gstin:
                raw_gstin, pan = _validate_gstin(raw_gstin, state)
                if db.scalar(select(Vendor.id).where(Vendor.gstin == raw_gstin)):
                    raise ValueError(f"GSTIN {raw_gstin} already exists")
            aliases = [a.strip() for a in row.get("aliases", "").split("|") if a.strip()]
            terms = int(row["payment_terms_days"]) if row.get("payment_terms_days") else None
            if terms is not None and terms < 0:
                raise ValueError("payment_terms_days cannot be negative")
            status_value = row.get("status", "active") or "active"
            if status_value not in {"active", "inactive", "blocked"}:
                raise ValueError("status must be active, inactive, or blocked")
            risk = row.get("risk_level", "low") or "low"
            if risk not in {"low", "medium", "high"}:
                raise ValueError("risk_level must be low, medium, or high")
            currency = (row.get("approved_currency") or "INR").upper()
            if len(currency) != 3 or not currency.isalpha():
                raise ValueError("approved_currency must be a three-letter code")
            db.add(Vendor(
                vendor_code=code, legal_name=name, trade_name=row.get("trade_name") or None, aliases=aliases,
                gstin=raw_gstin, pan=pan, state_code=state, address=row.get("address") or None,
                email=row.get("email") or None, phone=row.get("phone") or None,
                status=status_value, status_reason=row.get("status_reason") or None,
                approved_currency=currency, risk_level=risk,
                payment_terms_days=terms,
            ))
            counts["vendors"] += 1
        except (ValueError, InvalidOperation) as exc:
            raise _row_error("Vendor", row, exc) from exc
    db.flush()

    po_groups: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in po_rows:
        po_groups[row.get("po_number", "")].append(row)
    po_by_number: dict[str, PurchaseOrder] = {}
    for number, rows in po_groups.items():
        try:
            head = rows[0]
            number = _required(head, "po_number", "po_number")
            if len(number) > 40:
                raise ValueError("po_number cannot exceed 40 characters")
            vendor_code = _required(head, "vendor_code", "vendor_code")
            vendor = db.scalar(select(Vendor).where(Vendor.vendor_code == vendor_code))
            if vendor is None:
                raise ValueError(f"vendor_code {vendor_code} does not exist")
            if db.scalar(select(PurchaseOrder.id).where(PurchaseOrder.po_number == number)):
                raise ValueError(f"PO number {number} already exists")
            po_date = _date(head, "po_date", "po_date")
            total = _decimal(head, "taxable_total", "taxable_total", minimum=Decimal("0"))
            state = _required(head, "place_of_supply", "place_of_supply")
            if len(state) != 2 or not state.isdigit():
                raise ValueError("place_of_supply must be a two-digit state code")
            _validate_state_code(state, "place_of_supply")
            currency = (head.get("currency") or "INR").upper()
            if len(currency) != 3 or not currency.isalpha():
                raise ValueError("currency must be a three-letter code")
            status_value = head.get("status", "open") or "open"
            if status_value not in {"open", "closed", "cancelled"}:
                raise ValueError("status must be open, closed, or cancelled")
            price_tolerance = _decimal(head, "price_tolerance_pct", "price_tolerance_pct",
                                       minimum=Decimal("0"), maximum=Decimal("100")) if head.get("price_tolerance_pct") else None
            qty_tolerance = _decimal(head, "qty_tolerance_pct", "qty_tolerance_pct",
                                     minimum=Decimal("0"), maximum=Decimal("100")) if head.get("qty_tolerance_pct") else None
            po_header = ("vendor_code", "po_date", "status", "currency", "taxable_total", "payment_terms",
                         "place_of_supply", "price_tolerance_pct", "qty_tolerance_pct", "notes")
            po = PurchaseOrder(
                po_number=number, vendor=vendor, po_date=po_date, status=status_value,
                currency=currency, taxable_total=total,
                payment_terms=head.get("payment_terms") or None, place_of_supply=state,
                price_tolerance_pct=price_tolerance, qty_tolerance_pct=qty_tolerance,
                notes=head.get("notes") or None,
            )
            line_numbers: set[int] = set()
            if not _headers_match(rows, po_header, {"status": "open", "currency": "INR"}):
                raise ValueError("PO header values must be identical across all lines")
            for row in rows:
                line_no = _integer(row, "line_no", "line_no")
                if line_no in line_numbers:
                    raise ValueError(f"duplicate line_no {line_no} for PO {number}")
                line_numbers.add(line_no)
                if len(row.get("item_code", "")) > 40 or len(row.get("description", "")) > 300 or len(row.get("hsn_sac", "")) > 10 or len(row.get("uom", "")) > 20:
                    raise ValueError("PO line text exceeds the supported field length")
                po.items.append(PoItem(
                    line_no=line_no, item_code=row.get("item_code") or None,
                    description=_required(row, "description", "description"),
                    hsn_sac=row.get("hsn_sac") or None,
                    quantity=_decimal(row, "quantity", "quantity", minimum=Decimal("0.000001")),
                    uom=_required(row, "uom", "uom"),
                    unit_price=_decimal(row, "unit_price", "unit_price", minimum=Decimal("0")),
                    gst_rate=_decimal(row, "gst_rate", "gst_rate", minimum=Decimal("0"), maximum=Decimal("100")),
                ))
            db.add(po)
            po_by_number[number] = po
            counts["purchase_orders"] += 1
            counts["po_lines"] += len(rows)
        except (ValueError, InvalidOperation) as exc:
            raise _row_error("Purchase order", rows[0], exc) from exc
    db.flush()

    grn_groups: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in grn_rows:
        grn_groups[row.get("grn_number", "")].append(row)
    for number, rows in grn_groups.items():
        try:
            head = rows[0]
            po_number = _required(head, "po_number", "po_number")
            number = _required(head, "grn_number", "grn_number")
            if len(number) > 40:
                raise ValueError("grn_number cannot exceed 40 characters")
            po = po_by_number.get(po_number) or db.scalar(
                select(PurchaseOrder).options(selectinload(PurchaseOrder.items)).where(PurchaseOrder.po_number == po_number))
            if po is None:
                raise ValueError(f"PO {po_number} does not exist")
            if db.scalar(select(GoodsReceipt.id).where(GoodsReceipt.grn_number == number)):
                raise ValueError(f"GRN number {number} already exists")
            receipt_date = _date(head, "receipt_date", "receipt_date")
            status_value = head.get("status", "received") or "received"
            if status_value not in {"received", "partial", "rejected"}:
                raise ValueError("status must be received, partial, or rejected")
            if len(head.get("received_by", "")) > 100:
                raise ValueError("received_by cannot exceed 100 characters")
            grn_header = ("po_number", "receipt_date", "status", "received_by", "notes")
            receipt = GoodsReceipt(
                grn_number=number, po=po, receipt_date=receipt_date, status=status_value,
                received_by=head.get("received_by") or None, notes=head.get("notes") or None,
            )
            po_items = {item.line_no: item for item in po.items}
            line_numbers: set[int] = set()
            if not _headers_match(rows, grn_header, {"status": "received"}):
                raise ValueError("GRN header values must be identical across all lines")
            for row in rows:
                line_no = _integer(row, "line_no", "line_no")
                if line_no in line_numbers:
                    raise ValueError(f"duplicate line_no {line_no} for GRN {number}")
                line_numbers.add(line_no)
                if line_no not in po_items:
                    raise ValueError(f"line_no {line_no} is not present on PO {po_number}")
                received = _decimal(row, "received_qty", "received_qty", minimum=Decimal("0"))
                accepted = _decimal(row, "accepted_qty", "accepted_qty", minimum=Decimal("0"))
                if accepted > received:
                    raise ValueError("accepted_qty cannot exceed received_qty")
                receipt.items.append(GoodsReceiptItem(po_item=po_items[line_no], received_qty=received, accepted_qty=accepted))
            db.add(receipt)
            counts["goods_receipts"] += 1
            counts["receipt_lines"] += len(rows)
        except (ValueError, InvalidOperation) as exc:
            raise _row_error("Goods receipt", rows[0], exc) from exc

    db.flush()
    record(db, "master_data_csv_imported", "Imported company master data from CSV",
           actor=user.username, data={"counts": counts})
    db.commit()
    return {"status": "imported", **counts}
