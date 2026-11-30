"""Load synthetic master data from data/ into the database, and reset the demo environment."""
from __future__ import annotations

import json
import logging
import shutil
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import hash_token
from app.db.base import Base
from app.models import (
    ExceptionMemory,
    GoodsReceipt,
    GoodsReceiptItem,
    PoItem,
    PurchaseOrder,
    TaxReference,
    User,
    Vendor,
)
from app.services import audit, config_service
from app.utils.gstin import validate_gstin

log = logging.getLogger("apnexus.seed")


class SeedError(RuntimeError):
    pass


def load_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh, parse_float=Decimal)


def load_company(data_dir: Path) -> dict[str, Any]:
    return load_json(data_dir / "master" / "company.json")


def _d(value: Any) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def is_seeded(db: Session) -> bool:
    return (db.scalar(select(func.count()).select_from(Vendor)) or 0) > 0


def seed_master_data(db: Session, data_dir: Path) -> dict[str, int]:
    """Insert all reference data. Idempotent: does nothing if vendors already exist."""
    if is_seeded(db):
        return {}
    counts: dict[str, int] = {}
    master = data_dir / "master"

    # Vendors -----------------------------------------------------------------------------
    vendors: dict[str, Vendor] = {}
    for v in load_json(master / "vendors.json")["vendors"]:
        check = validate_gstin(v["gstin"])
        if not check.is_valid:
            raise SeedError(f"Seed vendor {v['vendor_code']} has invalid GSTIN {v['gstin']}: {check.errors}")
        if check.state_code != v["state_code"]:
            raise SeedError(f"Seed vendor {v['vendor_code']}: GSTIN state {check.state_code} ≠ state_code {v['state_code']}")
        vendor = Vendor(
            vendor_code=v["vendor_code"], legal_name=v["legal_name"], trade_name=v.get("trade_name"),
            aliases=v.get("aliases", []), gstin=check.normalized, pan=check.pan, state_code=v["state_code"],
            address=v.get("address"), email=v.get("email"), phone=v.get("phone"),
            bank_account_last4=v.get("bank_account_last4"), bank_ifsc=v.get("bank_ifsc"),
            status=v.get("status", "active"), status_reason=v.get("status_reason"),
            approved_currency=v.get("approved_currency", "INR"), risk_level=v.get("risk_level", "low"),
            payment_terms_days=v.get("payment_terms_days"),
        )
        db.add(vendor)
        vendors[vendor.vendor_code] = vendor
    db.flush()
    counts["vendors"] = len(vendors)

    # Purchase orders -------------------------------------------------------------------
    pos: dict[str, PurchaseOrder] = {}
    for p in load_json(master / "purchase_orders.json")["purchase_orders"]:
        if p["vendor_code"] not in vendors:
            raise SeedError(f"{p['po_number']} references unknown vendor {p['vendor_code']}")
        items = [
            PoItem(line_no=i["line_no"], item_code=i.get("item_code"), description=i["description"], hsn_sac=i.get("hsn_sac"),
                   quantity=_d(i["quantity"]), uom=i.get("uom", "NOS"), unit_price=_d(i["unit_price"]), gst_rate=_d(i["gst_rate"]))
            for i in p["items"]
        ]
        taxable_total = sum((it.quantity * it.unit_price for it in items), Decimal("0"))
        po = PurchaseOrder(
            po_number=p["po_number"], vendor_id=vendors[p["vendor_code"]].id, po_date=date.fromisoformat(p["po_date"]),
            status=p.get("status", "open"), currency=p.get("currency", "INR"), taxable_total=taxable_total,
            payment_terms=p.get("payment_terms"), place_of_supply=p["place_of_supply"],
            price_tolerance_pct=_d(p["price_tolerance_pct"]) if p.get("price_tolerance_pct") is not None else None,
            notes=p.get("scenario"), items=items,
        )
        db.add(po)
        pos[po.po_number] = po
    db.flush()
    counts["purchase_orders"] = len(pos)
    counts["po_items"] = sum(len(p.items) for p in pos.values())

    # Goods receipts --------------------------------------------------------------------
    received: dict[int, Decimal] = {}
    grn_count = 0
    for g in load_json(master / "goods_receipts.json")["goods_receipts"]:
        po = pos.get(g["po_number"])
        if po is None:
            raise SeedError(f"{g['grn_number']} references unknown PO {g['po_number']}")
        by_line = {it.line_no: it for it in po.items}
        grn_items = []
        for gi in g["items"]:
            po_item = by_line.get(gi["po_line_no"])
            if po_item is None:
                raise SeedError(f"{g['grn_number']} references unknown line {gi['po_line_no']} of {po.po_number}")
            accepted = _d(gi["accepted_qty"])
            if accepted > _d(gi["received_qty"]):
                raise SeedError(f"{g['grn_number']}: accepted > received")
            received[po_item.id] = received.get(po_item.id, Decimal("0")) + accepted
            if received[po_item.id] > po_item.quantity:
                raise SeedError(f"{g['grn_number']}: cumulative receipts exceed PO quantity for {po.po_number} line {po_item.line_no}")
            grn_items.append(GoodsReceiptItem(po_item_id=po_item.id, received_qty=_d(gi["received_qty"]), accepted_qty=accepted))
        db.add(GoodsReceipt(grn_number=g["grn_number"], po_id=po.id, receipt_date=date.fromisoformat(g["receipt_date"]),
                            status=g.get("status", "received"), received_by=g.get("received_by"), notes=g.get("notes"),
                            items=grn_items))
        grn_count += 1
    counts["goods_receipts"] = grn_count

    # Tax reference ---------------------------------------------------------------------
    tax = load_json(data_dir / "tax_reference" / "hsn_sac_rates.json")
    for r in tax["rates"]:
        db.add(TaxReference(
            code=r["code"], code_type=r["code_type"], description=r["description"], gst_rate=_d(r["gst_rate"]),
            cess_rate=_d(r.get("cess_rate", "0")), effective_from=date.fromisoformat(r["effective_from"]),
            effective_to=date.fromisoformat(r["effective_to"]) if r.get("effective_to") else None,
            dataset_version=tax["dataset_version"], source_note="Illustrative sample dataset — not an authoritative rate schedule",
        ))
    counts["tax_reference_data"] = len(tax["rates"])

    # Users -----------------------------------------------------------------------------
    users = load_json(master / "users.json")["users"]
    for u in users:
        db.add(User(username=u["username"], full_name=u["full_name"], role=u["role"],
                    approval_limit=_d(u["approval_limit"]) if u.get("approval_limit") else None,
                    api_token_hash=hash_token(u["token"])))
    counts["users"] = len(users)

    # Exception memory seed ------------------------------------------------------------
    records = load_json(master / "exception_memory.json")["records"]
    for m in records:
        db.add(ExceptionMemory(
            exception_type=m["exception_type"], vendor_id=vendors[m["vendor_code"]].id, item_code=m.get("item_code"),
            item_description=m.get("item_description"), hsn_sac=m.get("hsn_sac"), po_number=m.get("po_number"),
            source_invoice_ref=m.get("source_invoice_ref"), currency=m.get("currency", "INR"),
            original_values=m["original_values"], approved_values=m["approved_values"], resolution=m["resolution"],
            reason=m["reason"], contract_reference=m.get("contract_reference"), reviewer=m["reviewer"],
            approved_at=datetime.fromisoformat(m["approved_at"]), valid_from=date.fromisoformat(m["valid_from"]),
            valid_to=date.fromisoformat(m["valid_to"]) if m.get("valid_to") else None, reusable=bool(m["reusable"]),
            scope=m.get("scope", {}), status="active", origin="seed",
            max_quantity=_d(m["max_quantity"]) if m.get("max_quantity") else None,
            max_variance_value=_d(m["max_variance_value"]) if m.get("max_variance_value") else None,
        ))
    counts["exception_memory"] = len(records)

    counts["system_configurations"] = config_service.seed_defaults(db)
    audit.record(db, "master_data_seeded", "Synthetic master data loaded", data=counts)
    db.commit()
    log.info("master data seeded", extra={"data": counts})
    return counts


def reset_demo(db: Session, settings: Settings) -> dict[str, int]:
    """Wipe ALL data and stored files, then re-seed. Refused in production."""
    if settings.environment == "prod":
        raise PermissionError("Demo reset is disabled in production")
    for table in reversed(Base.metadata.sorted_tables):
        db.execute(delete(table))
    db.commit()
    db.expunge_all()  # objects loaded earlier in this session (e.g. the requesting user) no longer exist
    for sub in (settings.documents_dir, settings.quarantine_dir):
        if sub.exists():
            shutil.rmtree(sub)
    settings.ensure_dirs()
    counts = seed_master_data(db, settings.data_dir)
    audit.record(db, "demo_reset", "Demo environment reset: all transactional data removed and master data re-seeded",
                 actor="admin", data=counts)
    db.commit()
    return counts
