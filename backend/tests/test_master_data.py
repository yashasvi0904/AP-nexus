from __future__ import annotations

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import AuditLog, GoodsReceipt, Invoice, InvoiceDocument, PoItem, PurchaseOrder, Vendor
from app.utils.gstin import compute_check_char
from tests.conftest import ADMIN, CLERK


def _gstin() -> str:
    prefix = "29AABCU9603R1Z"
    return prefix + compute_check_char(prefix)


def _csv(name: str, content: str):
    return (name, content.encode("utf-8"), "text/csv")


def _invoice(*, vendor_id: int | None = None) -> int:
    with SessionLocal() as db:
        document = InvoiceDocument(
            original_filename="onboarding.pdf", safe_filename="onboarding.pdf", sha256="a" * 64, file_size=0,
            source="upload", validation_status="accepted", validation_details={},
        )
        db.add(document)
        db.flush()
        invoice = Invoice(public_id="APN-2026-ONBOARD-TEST", document_id=document.id, vendor_id=vendor_id)
        db.add(invoice)
        db.flush()
        invoice_id = invoice.id
        db.commit()
        return invoice_id


def test_admin_csv_import_creates_vendors_pos_receipts_and_audit(client, db):
    gstin = _gstin()
    files = {
        "vendors_file": _csv("vendors.csv", f"vendor_code,legal_name,state_code,gstin\nCSV1,CSV Supplier,29,{gstin}\n"),
        "purchase_orders_file": _csv(
            "purchase-orders.csv",
            "po_number,vendor_code,po_date,taxable_total,place_of_supply,line_no,description,quantity,uom,unit_price,gst_rate\n"
            "CSV-PO-1,CSV1,2026-11-01,200,29,1,Paper,2,REAM,100,18\n"
            "CSV-PO-1,CSV1,2026-11-01,200,29,2,Pens,1,BOX,0,18\n",
        ),
        "goods_receipts_file": _csv(
            "receipts.csv",
            "po_number,grn_number,receipt_date,line_no,received_qty,accepted_qty\n"
            "CSV-PO-1,CSV-GRN-1,2026-11-03,1,2,2\nCSV-PO-1,CSV-GRN-1,2026-11-03,2,1,1\n",
        ),
    }

    response = client.post("/api/master-data/import", files=files, headers=ADMIN)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "status": "imported", "vendors": 1, "purchase_orders": 1, "po_lines": 2,
        "goods_receipts": 1, "receipt_lines": 2,
    }
    db.expire_all()
    vendor = db.scalar(select(Vendor).where(Vendor.vendor_code == "CSV1"))
    po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number == "CSV-PO-1"))
    grn = db.scalar(select(GoodsReceipt).where(GoodsReceipt.grn_number == "CSV-GRN-1"))
    assert vendor and vendor.gstin == gstin
    assert po and len(po.items) == 2 and po.items[0].description == "Paper"
    assert grn and len(grn.items) == 2
    event = db.scalar(select(AuditLog).where(AuditLog.event_type == "master_data_csv_imported"))
    assert event and event.actor == "admin" and event.data["counts"]["goods_receipts"] == 1


def test_master_data_csv_import_is_admin_only(client):
    files = {"vendors_file": _csv("vendors.csv", "vendor_code,legal_name,state_code\nCSV2,Supplier,29\n")}
    response = client.post("/api/master-data/import", files=files, headers=CLERK)
    assert response.status_code == 403


def test_csv_import_rolls_back_everything_when_later_file_is_invalid(client, db):
    files = {
        "vendors_file": _csv("vendors.csv", "vendor_code,legal_name,state_code\nCSV3,Supplier,29\n"),
        "purchase_orders_file": _csv(
            "purchase-orders.csv",
            "po_number,vendor_code,po_date,taxable_total,place_of_supply,line_no,description,quantity,uom,unit_price,gst_rate\n"
            "CSV-PO-3,MISSING,2026-11-01,100,29,1,Paper,1,REAM,100,18\n",
        ),
    }
    response = client.post("/api/master-data/import", files=files, headers=ADMIN)
    assert response.status_code == 422
    db.expire_all()
    assert db.scalar(select(Vendor.id).where(Vendor.vendor_code == "CSV3")) is None


def test_invoice_onboarding_creates_vendor_and_po_but_no_receipt(client, db):
    invoice_id = _invoice()
    response = client.post(f"/api/master-data/onboard/{invoice_id}", headers=ADMIN, json={
        "vendor_code": "ONB-TEST", "legal_name": "Onboarded Supplier", "gstin": _gstin(), "state_code": "29",
        "po_number": "ONB-PO-1", "po_date": "2026-11-01", "taxable_total": "100",
        "place_of_supply": "29", "items": [{
            "line_no": 1, "description": "Paper", "quantity": "1", "uom": "REAM", "unit_price": "100", "gst_rate": "18",
        }],
    })
    assert response.status_code == 201, response.text
    assert response.json()["receipt_created"] is False
    db.expire_all()
    assert db.scalar(select(Vendor.id).where(Vendor.vendor_code == "ONB-TEST")) is not None
    assert db.scalar(select(PurchaseOrder.id).where(PurchaseOrder.po_number == "ONB-PO-1")) is not None
    assert db.scalar(select(PoItem.id).join(PurchaseOrder).where(PurchaseOrder.po_number == "ONB-PO-1")) is not None
    event = db.scalar(select(AuditLog).where(AuditLog.event_type == "master_data_onboarded"))
    assert event and event.invoice_id == invoice_id and event.actor == "admin"


def test_invoice_onboarding_rejects_non_admin_and_already_matched_vendor(client, db):
    with SessionLocal() as writer:
        vendor_id = writer.scalar(select(Vendor.id).where(Vendor.vendor_code == "V001"))
    assert vendor_id is not None
    invoice_id = _invoice(vendor_id=vendor_id)
    payload = {
        "vendor_code": "ONB-OTHER", "legal_name": "Other Supplier", "gstin": _gstin(), "state_code": "29",
        "po_number": "ONB-PO-2", "po_date": "2026-11-01", "taxable_total": "100",
        "place_of_supply": "29", "items": [{
            "line_no": 1, "description": "Paper", "quantity": "1", "uom": "REAM", "unit_price": "100", "gst_rate": "18",
        }],
    }
    assert client.post(f"/api/master-data/onboard/{invoice_id}", headers=CLERK, json=payload).status_code == 403
    assert client.post(f"/api/master-data/onboard/{invoice_id}", headers=ADMIN, json=payload).status_code == 409
