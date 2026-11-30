"""Synthetic data integrity, money storage, configuration versioning, migrations, demo reset."""
from __future__ import annotations

from decimal import Decimal

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, func, select

from app.db.base import Base
from app.models import (
    AuditLog,
    ExceptionMemory,
    GoodsReceipt,
    InvoiceDocument,
    PurchaseOrder,
    SystemConfiguration,
    TaxReference,
    Vendor,
)
from app.services import config_service
from app.services.config_service import ConfigError
from app.utils.gstin import validate_gstin
from tests.conftest import ADMIN, CLERK


# ---------- Seed integrity ----------
def test_seed_counts(db):
    assert db.scalar(select(func.count()).select_from(Vendor)) == 8
    assert db.scalar(select(func.count()).select_from(PurchaseOrder)) == 12
    assert db.scalar(select(func.count()).select_from(GoodsReceipt)) == 14
    assert db.scalar(select(func.count()).select_from(TaxReference)) == 16
    assert db.scalar(select(func.count()).select_from(ExceptionMemory)) == 3


def test_vendor_gstins_valid_and_consistent(db):
    for v in db.scalars(select(Vendor)):
        r = validate_gstin(v.gstin)
        assert r.is_valid, (v.vendor_code, r.errors)
        assert r.state_code == v.state_code
        assert r.pan == v.pan


@pytest.mark.parametrize("po_number,total", [
    ("PO-2026-0101", "71300"), ("PO-2026-0302", "400000"), ("PO-2026-0501", "100000"),
    ("PO-2026-0601", "49000"), ("PO-2026-0901", "120000"),
])
def test_po_totals_are_exact(db, po_number, total):
    po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number == po_number))
    assert po.taxable_total == Decimal(total)
    assert sum(i.quantity * i.unit_price for i in po.items) == po.taxable_total


def test_scenario_data_shapes(db):
    # EC-4: PO-2026-0501 fully received across 3 GRNs
    po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number == "PO-2026-0501"))
    assert len(po.receipts) == 3
    assert sum(gi.accepted_qty for g in po.receipts for gi in g.items) == Decimal("10000")
    # Partial delivery: 2 of 4 printers
    po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number == "PO-2026-0303"))
    assert sum(gi.accepted_qty for g in po.receipts for gi in g.items) == Decimal("2")
    # Blocked vendor and look-alike inactive vendor exist
    assert db.scalar(select(Vendor.status).where(Vendor.vendor_code == "V006")) == "blocked"
    assert db.scalar(select(Vendor.status).where(Vendor.vendor_code == "V007")) == "inactive"


def test_bank_details_are_masked_in_api(client):
    vendors = client.get("/api/vendors").json()
    assert all(v["bank_account_masked"].startswith("XXXX") for v in vendors)
    assert all("bank_account_last4" not in v for v in vendors)


# ---------- Money column type ----------
def test_money_roundtrip_is_exact(db):
    v = db.scalar(select(Vendor).limit(1))
    po = PurchaseOrder(po_number="PO-TEST-0001", vendor_id=v.id, po_date=__import__("datetime").date(2026, 11, 1),
                       taxable_total=Decimal("0.1") + Decimal("0.2"), place_of_supply="29")
    db.add(po)
    db.commit()
    db.expire_all()
    stored = db.scalar(select(PurchaseOrder.taxable_total).where(PurchaseOrder.po_number == "PO-TEST-0001"))
    assert stored == Decimal("0.3") and isinstance(stored, Decimal)


def test_money_column_refuses_float(db):
    v = db.scalar(select(Vendor).limit(1))
    db.add(PurchaseOrder(po_number="PO-TEST-0002", vendor_id=v.id, po_date=__import__("datetime").date(2026, 11, 1),
                         taxable_total=0.3, place_of_supply="29"))
    with pytest.raises(Exception, match="Floats are not allowed"):
        db.flush()
    db.rollback()


def test_decimal_serialised_as_string_in_api(client):
    po = client.get("/api/purchase-orders/PO-2026-0501").json()
    assert po["taxable_total"] == "100000.00" or Decimal(po["taxable_total"]) == Decimal("100000")
    assert isinstance(po["taxable_total"], str)
    assert po["vendor_code"] == "V004" and len(po["receipts"]) == 3


# ---------- Configuration ----------
def test_config_defaults_seeded(db):
    assert config_service.get(db, "tolerance.price_pct") == Decimal("2.0")
    assert config_service.get(db, "po.overbilling_action") == "pending"
    snap = config_service.snapshot(db)
    assert set(snap) == set(config_service.CONFIG_DEFINITIONS)


def test_config_change_is_versioned_and_audited(db):
    config_service.set_value(db, "tolerance.price_pct", "5", changed_by="admin", reason="Demo: widen tolerance")
    db.commit()
    assert config_service.get(db, "tolerance.price_pct") == Decimal("5")
    hist = config_service.history(db, "tolerance.price_pct")
    assert [h.version for h in hist] == [2, 1]
    assert [h.is_active for h in hist] == [True, False]
    assert db.scalar(select(AuditLog).where(AuditLog.event_type == "config_changed")) is not None


@pytest.mark.parametrize("key,value", [
    ("tolerance.price_pct", "-1"), ("tolerance.price_pct", "abc"), ("po.overbilling_action", "approve"),
    ("memory.enabled", "maybe"), ("ocr.max_attempts", 99), ("unknown.key", 1),
])
def test_invalid_config_values_rejected(db, key, value):
    with pytest.raises(ConfigError):
        config_service.set_value(db, key, value, changed_by="admin", reason="test")


def test_config_api_requires_admin(client):
    body = {"value": "3", "reason": "tighten"}
    assert client.put("/api/config/tolerance.price_pct", json=body, headers=CLERK).status_code == 403
    r = client.put("/api/config/tolerance.price_pct", json=body, headers=ADMIN)
    assert r.status_code == 200 and r.json()["version"] == 2
    assert client.put("/api/config/tolerance.price_pct", json={"value": "x", "reason": "bad"}, headers=ADMIN).status_code == 400


# ---------- Migrations match models ----------
def test_alembic_migration_matches_models(tmp_path):
    from app.cli import run_migrations

    url = f"sqlite:///{(tmp_path / 'mig.db').as_posix()}"
    run_migrations(url)
    engine = create_engine(url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    engine.dispose()
    assert diff == [], diff


# ---------- Demo reset ----------
def test_demo_reset_wipes_transactions_and_reseeds(client, db, files):
    client.post("/api/invoices/upload", files={"file": ("a.pdf", files["text_pdf"], "application/pdf")})
    client.put("/api/config/tolerance.price_pct", json={"value": "9", "reason": "temp"}, headers=ADMIN)
    assert client.post("/api/demo/reset", headers=CLERK).status_code == 403
    r = client.post("/api/demo/reset", headers=ADMIN)
    assert r.status_code == 200 and r.json()["seeded"]["vendors"] == 8
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(InvoiceDocument)) == 0
    assert config_service.get(db, "tolerance.price_pct") == Decimal("2.0")
    assert db.scalar(select(func.count()).select_from(SystemConfiguration)) == len(config_service.CONFIG_DEFINITIONS)
