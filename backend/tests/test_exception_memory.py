"""Phase 5: exception memory — reuse within scope (EC-6), every guardrail, reviewer feedback loop."""
from __future__ import annotations

from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import select

from app.models import AuditLog, ExceptionMemory, Invoice, InvoiceCheck, PoItem, PurchaseOrder, Vendor
from app.services import config_service
from app.services.checks import CheckResult
from app.services.exception_memory import evaluate, run_for_invoice
from tests.conftest import ADMIN, CLERK, sample

REVIEWER = {"X-User-Token": "dev-reviewer-token"}


def _up(client, name):
    body = client.post("/api/invoices/upload", files={"file": (name, sample(name))}).json()
    return client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()["invoices"][0]


def _item(db, po_number, line_no):
    po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number == po_number))
    return next(i for i in po.items if i.line_no == line_no)


def _vendor(db, code):
    return db.scalar(select(Vendor.id).where(Vendor.vendor_code == code))


def _variance(item: PoItem, price: str, severity="high") -> CheckResult:
    return CheckResult("po_match", "PRICE", "warn", "variance", severity=severity, finding="PRICE_VARIANCE",
                       expected=item.unit_price, actual=D(price), evidence={"po_item_ids": [item.id]})


def _inv(db, vendor, on=date(2026, 11, 20), currency="INR"):
    return Invoice(id=1, public_id="APN-T", document_id=1, vendor_id=_vendor(db, vendor), invoice_date=on, currency=currency)


def _reasons(v, label="EXM-0001"):
    return next(c for c in v.candidates if c.label == label).reasons


# ------------------------------------------------------------------ EC-6 end to end
def test_ec6a_resolved_by_memory_with_evidence(client, db):
    inv = _up(client, "EC6a_vindhya_price_10500.pdf")
    assert inv["decision_codes"] == []  # the variance is resolved, not hidden
    var = db.scalar(select(InvoiceCheck).where(InvoiceCheck.invoice_id == inv["id"], InvoiceCheck.finding_code == "PRICE_VARIANCE"))
    assert var.result == "warn" and var.resolved_by == "memory:1"  # original evidence kept, marked resolved
    mem = db.scalar(select(InvoiceCheck).where(InvoiceCheck.invoice_id == inv["id"], InvoiceCheck.check_code == "EXCEPTION_MEMORY"))
    assert mem.result == "pass" and mem.evidence["memory_label"] == "EXM-0001" and mem.evidence["contract_reference"] == "CA-2026-014"
    assert mem.evidence["resolves_check_id"] == var.id
    db.rollback()
    assert db.get(ExceptionMemory, 1).times_used == 1
    assert db.scalar(select(AuditLog).where(AuditLog.event_type == "memory_applied", AuditLog.invoice_id == inv["id"]))
    final = db.get(Invoice, inv["id"])
    assert final.status == "APPROVED" and "resolved by exception memory EXM-0001" in final.explanation
    lookups = client.get(f"/api/invoices/{inv['id']}/memory").json()["lookups"]
    assert lookups[0]["applied"] is True
    usage = client.get("/api/exceptions/1/usage").json()
    assert usage["times_used"] == 1 and any(h["invoice_id"] == inv["id"] for h in usage["history"])


def test_ec6b_above_ceiling_goes_to_review(client, db):
    inv = _up(client, "EC6b_vindhya_price_10800.pdf")
    assert inv["decision_codes"] == ["PRICE_VARIANCE"]
    lookup = client.get(f"/api/invoices/{inv['id']}/memory").json()["lookups"][0]
    assert lookup["applied"] is False and "exceeds the approved ceiling ₹10,500.00" in lookup["candidates"][0]["reasons"][0]


def test_hard_control_findings_are_reported_not_looked_up(client):
    inv = _up(client, "X2_deccan_partial_delivery.pdf")
    stage = next(s for s in client.get(f"/api/invoices/{inv['id']}").json()["invoice"]["pipeline"] if s["key"] == "exceptions")
    assert "QTY_OVER_RECEIVED" in stage["summary"] and "never resolved by past approvals" in stage["summary"]


# ------------------------------------------------------------------ guardrails (unit)
def test_expired_record_is_not_reused(db):
    v = evaluate(db, _inv(db, "V002"), _variance(_item(db, "PO-2026-0302", 2), "11900"), blocking=[], auto_apply=True)
    assert not v.applied and "expired on 30 Jun 2026" in _reasons(v, "EXM-0002")


def test_one_off_record_is_not_reused(db):
    v = evaluate(db, _inv(db, "V001"), _variance(_item(db, "PO-2026-0101", 1), "262"), blocking=[], auto_apply=True)
    assert not v.applied and any("one-off" in r for r in _reasons(v, "EXM-0003"))


def test_different_product_of_same_vendor(db):
    v = evaluate(db, _inv(db, "V008"), _variance(_item(db, "PO-2026-0601", 2), "500"), blocking=[], auto_apply=True)
    assert not v.applied and any("different product (VEW-HPK-200 vs VEW-SEAL-50)" in r for r in _reasons(v))


@pytest.mark.parametrize("kw,expected", [
    ({"on": date(2027, 4, 15)}, "expired on 31 Mar 2027"),
    ({"on": date(2026, 7, 1)}, "not valid until 01 Aug 2026"),
    ({"currency": "USD"}, "different currency"),
])
def test_validity_window_and_currency(db, kw, expected):
    v = evaluate(db, _inv(db, "V008", **kw), _variance(_item(db, "PO-2026-0601", 1), "10500"), blocking=[], auto_apply=True)
    assert not v.applied and any(expected in r for r in _reasons(v))


def test_revoked_and_po_restricted_records(db):
    m = db.get(ExceptionMemory, 1)
    m.scope = {**m.scope, "po_number_only": "PO-2026-0455"}
    v = evaluate(db, _inv(db, "V008"), _variance(_item(db, "PO-2026-0601", 1), "10500"), blocking=[], auto_apply=True)
    assert "approval limited to PO-2026-0455" in _reasons(v)
    m.status = "revoked"
    v = evaluate(db, _inv(db, "V008"), _variance(_item(db, "PO-2026-0601", 1), "10500"), blocking=[], auto_apply=True)
    assert "revoked" in _reasons(v)
    db.rollback()


def test_never_applied_next_to_a_critical_finding(db):
    checks = [CheckResult("vendor", "VENDOR_STATUS", "fail", "blocked", severity="critical", finding="VENDOR_BLOCKED"),
              _variance(_item(db, "PO-2026-0601", 1), "10500")]
    out, verdicts = run_for_invoice(db, _inv(db, "V008"), checks, eligible_types=["PRICE_VARIANCE"], auto_apply=True)
    assert not verdicts[0].applied and "VENDOR_BLOCKED" in verdicts[0].note and checks[1].resolved_by is None
    db.rollback()


def test_auto_apply_off_only_suggests(db):
    checks = [_variance(_item(db, "PO-2026-0601", 1), "10500")]
    out, verdicts = run_for_invoice(db, _inv(db, "V008"), checks, eligible_types=["PRICE_VARIANCE"], auto_apply=False)
    assert not verdicts[0].applied and "suggested only" in verdicts[0].note and checks[0].resolved_by is None
    assert out[0].result == "uncertain"
    db.rollback()


def test_hard_controls_cannot_be_made_eligible_by_configuration(db):
    checks = [CheckResult("po_match", "PO_BALANCE", "fail", "over", severity="high", finding="PO_OVERBILLED", evidence={})]
    out, verdicts = run_for_invoice(db, _inv(db, "V008"), checks, eligible_types=["PO_OVERBILLED", "QTY_OVER_PO"], auto_apply=True)
    assert verdicts == [] and out == []


def test_memory_switched_off(client, db):
    config_service.set_value(db, "memory.enabled", False, changed_by="admin", reason="test")
    db.commit()
    inv = _up(client, "EC6a_vindhya_price_10500.pdf")
    assert inv["decision_codes"] == ["PRICE_VARIANCE"]


# ------------------------------------------------------------------ reviewer feedback loop
def test_reviewer_feedback_creates_scoped_memory_that_is_then_reused(client, db):
    inv = _up(client, "EC6b_vindhya_price_10800.pdf")
    chk = db.scalar(select(InvoiceCheck).where(InvoiceCheck.invoice_id == inv["id"], InvoiceCheck.finding_code == "PRICE_VARIANCE"))
    # capped at 20 kits → exposure (10,800 − 10,000) × 20 = ₹16,000, within the reviewer's authority (Fix 2)
    body = {"invoice_id": inv["id"], "check_id": chk.id, "reason": "Contract amendment CA-2026-019 raised the price to Rs 10,800",
            "contract_reference": "CA-2026-019", "reusable": True, "max_quantity": "20"}
    assert client.post("/api/exceptions", json=body, headers=CLERK).status_code == 403
    assert client.post("/api/exceptions", json={**body, "max_unit_price": "11000"}, headers=REVIEWER).status_code == 400
    clash = client.post("/api/exceptions", json=body, headers=REVIEWER)
    assert clash.status_code == 409 and "EXM-0001" in clash.json()["detail"]  # overlapping reusable record must be revoked first
    assert client.post("/api/exceptions/1/revoke", json={"reason": "superseded by CA-2026-019"}, headers=REVIEWER).status_code == 200
    created = client.post("/api/exceptions", json=body, headers=REVIEWER)
    assert created.status_code == 201
    new = created.json()
    assert new["scope"]["max_unit_price"] == "10800.00" and new["reusable"] is True and new["item_code"] == "VEW-HPK-200"

    # the same invoice re-processed is now covered by the new, reviewer-created record
    r = client.post(f"/api/invoices/{inv['id']}/retry-extraction", json={"reason": "new contract on file"})
    rerun = client.get(f"/api/jobs/{r.json()['job_id']}/snapshot").json()["invoices"][0]
    assert rerun["decision_codes"] == []
    lookup = client.get(f"/api/invoices/{rerun['id']}/memory").json()["lookups"][0]
    assert lookup["applied"] and lookup["memory_label"] == new["label"]
    db.rollback()  # end this session's read snapshot (SQLite WAL) before reading what the API wrote
    assert db.scalar(select(AuditLog).where(AuditLog.event_type == "memory_created"))


def test_feedback_validation(client, db):
    inv = _up(client, "EC7_sahyadri_wrong_gst.pdf")
    tax = db.scalar(select(InvoiceCheck).where(InvoiceCheck.invoice_id == inv["id"], InvoiceCheck.finding_code == "TAX_TYPE_MISMATCH"))
    r = client.post("/api/exceptions", json={"invoice_id": inv["id"], "check_id": tax.id, "reason": "tax looked fine to me",
                                             "reusable": True}, headers=REVIEWER)
    assert r.status_code == 400 and "Only PRICE_VARIANCE" in r.json()["detail"]


def test_policy_endpoint(client):
    p = client.get("/api/exceptions/policy").json()
    assert p["eligible_types"] == ["PRICE_VARIANCE"] and "PO_OVERBILLED" in p["never_eligible"] and len(p["guardrails"]) >= 6
    labels = [m["label"] for m in client.get("/api/exceptions").json()]
    assert labels and all(l.startswith("EXM-") for l in labels)
