"""Regression tests for the six Phase 5 governance fixes: revocation (1), authority (2), caps (3),
overlap (4), usage counts (5), concurrency (6)."""
from __future__ import annotations

import threading
from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import func, select

from app.models import (AuditLog, ExceptionMemory, ExceptionMemoryUsage, Invoice, InvoiceCheck, InvoiceDocument, PoItem,
                        PurchaseOrder, ReviewTask)
from app.repositories.memory_usage_repo import claim
from app.services.exception_memory import find_overlap, periods_overlap, resolution_problems
from tests.conftest import ADMIN, sample

R_MEHTA = {"X-User-Token": "dev-reviewer-token"}    # reviewer, approval limit ₹10,00,000
A_IYER = {"X-User-Token": "dev-reviewer2-token"}    # reviewer, approval limit ₹1,00,000


def _up(client, name):
    body = client.post("/api/invoices/upload", files={"file": (name, sample(name))}).json()
    return client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()["invoices"][0]



def _keep_pending(db):
    """Phase 6 auto-approves clean invoices. To exercise behaviour on NON-final invoices, lower the
    auto-approval limit so they stay PENDING (ABOVE_AUTO_APPROVAL_LIMIT) — every other check unchanged."""
    from app.services import config_service

    config_service.set_value(db, "approval.auto_approve_limit", "50000", changed_by="admin", reason="test: keep invoices non-final")
    db.commit()


def _ec6a(client, db, keep_pending=True):
    if keep_pending:
        _keep_pending(db)
    inv = _up(client, "EC6a_vindhya_price_10500.pdf")
    db.rollback()
    return inv


def _usages(db, memory_id):
    db.rollback()
    db.expire_all()  # also drop objects cached earlier in this session (rollback is a no-op without an open transaction)
    return db.scalars(select(ExceptionMemoryUsage).where(ExceptionMemoryUsage.memory_id == memory_id)
                      .order_by(ExceptionMemoryUsage.id)).all()


def _kit(db) -> PoItem:
    po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number == "PO-2026-0601"))
    return next(i for i in po.items if i.line_no == 1)


def _bare_invoices(db, n: int) -> list[int]:
    doc = InvoiceDocument(original_filename="g.pdf", safe_filename="g.pdf", sha256="g" * 64, file_size=1, validation_status="accepted")
    db.add(doc)
    db.flush()
    ids = []
    for k in range(n):
        inv = Invoice(public_id=f"APN-G-{k}", document_id=doc.id, status="PROCESSING", pipeline=[], decision_codes=[])
        db.add(inv)
        db.flush()
        ids.append(inv.id)
    db.commit()
    return ids


def _set_caps(db, memory_id=1, qty=None, value=None):
    m = db.get(ExceptionMemory, memory_id)
    m.max_quantity, m.max_variance_value = qty, value
    db.commit()


# ============================================================ FIX 1 — revocation
def test_revocation_reopens_non_final_invoice(client, db):
    inv = _ec6a(client, db)
    assert inv["status"] == "PENDING" and inv["decision_codes"] == ["ABOVE_AUTO_APPROVAL_LIMIT"]  # price variance resolved by memory
    r = client.post("/api/exceptions/1/revoke", json={"reason": "CA-2026-014 found to be unsigned"}, headers=R_MEHTA).json()
    assert r["reopened_invoices"] == [inv["public_id"]] and r["flagged_final_invoices"] == []
    db.rollback()
    i = db.get(Invoice, inv["id"])
    assert i.status == "PENDING" and "PRICE_VARIANCE" in i.decision_codes and "EXM-0001 was revoked" in i.status_reason
    var = db.scalar(select(InvoiceCheck).where(InvoiceCheck.invoice_id == i.id, InvoiceCheck.finding_code == "PRICE_VARIANCE"))
    assert var.resolved_by is None and var.result == "warn"  # re-opened; original evidence untouched
    assert db.scalar(select(InvoiceCheck).where(InvoiceCheck.invoice_id == i.id, InvoiceCheck.check_code == "EXCEPTION_MEMORY_REVOKED"))
    assert [u.status for u in _usages(db, 1)] == ["invalidated"] and db.get(ExceptionMemory, 1).times_used == 0
    ev = db.scalar(select(AuditLog).where(AuditLog.event_type == "memory_revoked"))
    assert ev.actor == "r.mehta" and ev.data["reopened_invoices"] == [inv["public_id"]] and ev.data["reason"] and ev.data["revoked_at"]


def test_revoked_record_is_never_reused(client, db):
    inv = _ec6a(client, db)
    client.post("/api/exceptions/1/revoke", json={"reason": "withdrawn"}, headers=R_MEHTA)
    r = client.post(f"/api/invoices/{inv['id']}/retry-extraction", json={"reason": "re-run"})
    rerun = client.get(f"/api/jobs/{r.json()['job_id']}/snapshot").json()["invoices"][0]
    assert "PRICE_VARIANCE" in rerun["decision_codes"]
    lookup = client.get(f"/api/invoices/{rerun['id']}/memory").json()["lookups"][0]
    assert lookup["applied"] is False and "revoked on" in lookup["candidates"][0]["reasons"][0]


def test_decision_time_guard_and_revocation_just_before_decision(client, db):
    inv = _ec6a(client, db)
    assert resolution_problems(db, inv["id"]) == []
    # a revocation landing between processing and the decision (record flipped, invoice not yet updated)
    db.get(ExceptionMemory, 1).status = "revoked"
    db.commit()
    assert "EXM-0001, which is no longer active" in resolution_problems(db, inv["id"])[0]
    db.get(ExceptionMemory, 1).status = "active"
    db.commit()
    # the full revocation path, immediately before a decision: nothing memory-backed remains to approve on
    client.post("/api/exceptions/1/revoke", json={"reason": "withdrawn just before payment run"}, headers=R_MEHTA)
    db.rollback()
    assert resolution_problems(db, inv["id"]) == []
    assert "PRICE_VARIANCE" in db.get(Invoice, inv["id"]).decision_codes  # the finding is open again


def test_final_invoice_is_flagged_not_changed(client, db):
    inv = _ec6a(client, db, keep_pending=False)  # the decision engine approves it (memory resolved the variance)
    i = db.get(Invoice, inv["id"])
    assert i.status == "APPROVED"
    r = client.post("/api/exceptions/1/revoke", json={"reason": "contract dispute"}, headers=R_MEHTA).json()
    assert r["flagged_final_invoices"] == [inv["public_id"]] and r["reopened_invoices"] == []
    db.rollback()
    i = db.get(Invoice, inv["id"])
    assert i.status == "APPROVED" and i.decision_codes == []
    var = db.scalar(select(InvoiceCheck).where(InvoiceCheck.invoice_id == i.id, InvoiceCheck.finding_code == "PRICE_VARIANCE"))
    assert var.resolved_by == "memory:1"  # history preserved
    assert [u.status for u in _usages(db, 1)] == ["final_flagged"]
    task = db.scalar(select(ReviewTask).where(ReviewTask.invoice_id == i.id))
    assert task.task_type == "MEMORY_REVOKED_AFTER_FINAL" and task.priority == "high"


# ============================================================ FIX 2 — authority
def _ec6b_check(client, db):
    inv = _up(client, "EC6b_vindhya_price_10800.pdf")
    db.rollback()
    chk = db.scalar(select(InvoiceCheck).where(InvoiceCheck.invoice_id == inv["id"], InvoiceCheck.finding_code == "PRICE_VARIANCE"))
    return inv, chk


def _body(inv, chk, **kw):
    # valid from Apr 2027 → does not overlap EXM-0001 (ends 31 Mar 2027)
    return {"invoice_id": inv["id"], "check_id": chk.id, "reason": "Revised rate card RC-2027 for HPK-200 kits",
            "contract_reference": "RC-2027", "valid_from": "2027-04-01", "valid_to": "2027-09-30", **kw}


def test_reviewer_within_authority(client, db):
    inv, chk = _ec6b_check(client, db)
    r = client.post("/api/exceptions", json=_body(inv, chk, reusable=True, max_quantity="100"), headers=R_MEHTA)
    assert r.status_code == 201  # exposure 800 × 100 = ₹80,000 ≤ ₹10,00,000


def test_reviewer_beyond_authority_is_refused_and_audited(client, db):
    inv, chk = _ec6b_check(client, db)
    r = client.post("/api/exceptions", json=_body(inv, chk, reusable=True, max_quantity="200"), headers=A_IYER)
    assert r.status_code == 403 and "₹1,60,000.00 exceeds your approval limit ₹1,00,000.00" in r.json()["detail"]
    r = client.post("/api/exceptions", json=_body(inv, chk, reusable=True), headers=A_IYER)
    assert r.status_code == 403 and "unlimited exposure" in r.json()["detail"]
    db.rollback()
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.event_type == "memory_create_denied")) == 2


def test_admin_may_create_uncapped_and_open_ended(client, db):
    inv, chk = _ec6b_check(client, db)
    assert client.post("/api/exceptions", json=_body(inv, chk, reusable=True, open_ended=True), headers=R_MEHTA).status_code == 400
    r = client.post("/api/exceptions", json=_body(inv, chk, reusable=True, open_ended=True), headers=ADMIN)
    assert r.status_code == 201 and r.json()["valid_to"] is None


def test_one_off_needs_no_authority_and_large_permitted_exposure(client, db):
    inv, chk = _ec6b_check(client, db)
    assert client.post("/api/exceptions", json=_body(inv, chk, reusable=False), headers=A_IYER).status_code == 201
    big = client.post("/api/exceptions", json=_body(inv, chk, reusable=True, max_variance_value="900000"), headers=R_MEHTA)
    assert big.status_code == 201 and big.json()["utilisation"]["max_variance_value"] == "900000"


# ============================================================ FIX 3 — caps
def test_quantity_cap_is_enforced_and_exhausted(db):
    kit = _kit(db)
    _set_caps(db, qty=D("8"))
    a, b, c = _bare_invoices(db, 3)
    assert claim(1, a, None, kit.id, D("4"), D("10500"), D("10000")).ok
    assert claim(1, b, None, kit.id, D("4"), D("10500"), D("10000")).ok
    third = claim(1, c, None, kit.id, D("1"), D("10500"), D("10000"))
    assert not third.ok and "8 of 8 units already covered" in third.reason and "cap exhausted" in third.reason


def test_value_cap_is_enforced(db):
    kit = _kit(db)
    _set_caps(db, value=D("2000"))
    a, b = _bare_invoices(db, 2)
    assert claim(1, a, None, kit.id, D("4"), D("10500"), D("10000")).ok   # 4 × 500 = 2,000
    refused = claim(1, b, None, kit.id, D("1"), D("10500"), D("10000"))
    assert not refused.ok and "value cap" in refused.reason


def test_cap_blocks_pipeline_reuse_and_utilisation_is_visible(client, db):
    _set_caps(db, qty=D("2"))  # EC-6a needs 4 kits
    inv = _ec6a(client, db)
    assert "PRICE_VARIANCE" in inv["decision_codes"]
    reason = client.get(f"/api/invoices/{inv['id']}/memory").json()["lookups"][0]["candidates"][0]["reasons"][0]
    assert "quantity cap: 0 of 2 units already covered, this invoice needs 4" in reason
    _set_caps(db, qty=D("50"))
    inv2 = client.get(f"/api/jobs/{client.post(f'/api/invoices/{inv['id']}/retry-extraction').json()['job_id']}/snapshot").json()["invoices"][0]
    assert inv2["decision_codes"] == ["ABOVE_AUTO_APPROVAL_LIMIT"]  # the variance is now covered by memory
    util = next(m for m in client.get("/api/exceptions").json() if m["id"] == 1)["utilisation"]
    assert (util["covered_quantity"], util["quantity_remaining"], util["invoices"]) == ("4", "46", 1)


# ============================================================ FIX 4 — overlap
@pytest.mark.parametrize("a,b,expected", [
    ((date(2026, 1, 1), date(2026, 6, 30)), (date(2026, 6, 1), date(2026, 12, 31)), True),    # overlapping dated
    ((date(2026, 1, 1), date(2026, 6, 30)), (date(2026, 7, 1), date(2026, 12, 31)), False),   # adjacent, no overlap
    ((date(2026, 1, 1), None), (date(2030, 1, 1), date(2030, 2, 1)), True),                   # existing open-ended
    ((date(2026, 1, 1), date(2026, 6, 30)), (date(2026, 3, 1), None), True),                  # new open-ended
    ((date(2026, 1, 1), date(2026, 6, 30)), (date(2026, 7, 1), None), False),                 # new open-ended, starts after
    ((date(2026, 1, 1), None), (date(2027, 1, 1), None), True),                               # both open-ended
])
def test_period_overlap(a, b, expected):
    assert periods_overlap(*a, *b) is expected and periods_overlap(*b, *a) is expected


def test_overlap_respects_vendor_and_product(db):
    m = db.get(ExceptionMemory, 1)
    m.valid_to = None  # make EXM-0001 open-ended
    db.flush()
    hit = find_overlap(db, vendor_id=m.vendor_id, item_code="VEW-HPK-200", currency="INR", start=date(2030, 1, 1), end=None)
    assert hit is not None and hit.id == 1  # an open-ended record blocks any later period
    assert find_overlap(db, vendor_id=m.vendor_id, item_code="VEW-SEAL-50", currency="INR", start=date(2030, 1, 1), end=None) is None
    other_vendor = db.get(ExceptionMemory, 2).vendor_id
    assert find_overlap(db, vendor_id=other_vendor, item_code="VEW-HPK-200", currency="INR", start=date(2030, 1, 1), end=None) is None
    db.rollback()


# ============================================================ FIX 5 — usage counts
def test_reprocessing_does_not_inflate_usage(client, db):
    inv = _ec6a(client, db)
    for _ in range(2):
        job = client.post(f"/api/invoices/{inv['id']}/retry-extraction").json()["job_id"]
        inv = client.get(f"/api/jobs/{job}/snapshot").json()["invoices"][0]
    db.rollback()
    assert db.get(ExceptionMemory, 1).times_used == 1
    assert [u.status for u in _usages(db, 1)] == ["released", "released", "active"]
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.event_type == "memory_applied")) == 3  # history kept
    util = client.get("/api/exceptions/1/usage").json()["utilisation"]
    assert util["covered_quantity"] == "4" and util["history_rows"] == 3


def test_replacement_by_another_record_moves_the_use(db):
    kit = _kit(db)
    m2 = ExceptionMemory(exception_type="PRICE_VARIANCE", vendor_id=db.get(ExceptionMemory, 1).vendor_id, item_code="VEW-HPK-200",
                         currency="INR", original_values={}, approved_values={"unit_price": "10600"}, resolution="APPROVE",
                         reason="newer", reviewer="r.mehta", approved_at=db.get(ExceptionMemory, 1).approved_at,
                         valid_from=date(2026, 8, 1), valid_to=date(2027, 3, 31), reusable=True, scope={"max_unit_price": "10600"},
                         status="active", origin="review")
    db.add(m2)
    db.commit()
    (inv,) = _bare_invoices(db, 1)
    assert claim(1, inv, None, kit.id, D("4"), D("10500"), D("10000")).ok
    assert claim(m2.id, inv, None, kit.id, D("4"), D("10500"), D("10000")).ok
    db.rollback()
    assert [u.status for u in _usages(db, 1)] == ["replaced"] and db.get(ExceptionMemory, 1).times_used == 0
    assert db.get(ExceptionMemory, m2.id).times_used == 1


# ============================================================ FIX 6 — concurrency
def _race(memory_id, invoice_ids, qty):
    kit_id = {}
    barrier = threading.Barrier(len(invoice_ids))
    results = {}

    def worker(inv_id):
        barrier.wait()
        results[inv_id] = claim(memory_id, inv_id, None, kit_id["id"], qty, D("10500"), D("10000"))

    return worker, results, kit_id


def test_concurrent_claims_never_exceed_a_cap(db):
    kit = _kit(db)
    _set_caps(db, qty=D("6"))
    ids = _bare_invoices(db, 2)
    worker, results, kit_id = _race(1, ids, D("4"))
    kit_id["id"] = kit.id
    threads = [threading.Thread(target=worker, args=(i,)) for i in ids]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(r.ok for r in results.values()) == [False, True]
    db.rollback()
    assert db.get(ExceptionMemory, 1).times_used == 1


def test_concurrent_valid_claims_are_both_counted(db):
    kit = _kit(db)
    _set_caps(db, qty=D("10"))
    ids = _bare_invoices(db, 2)
    worker, results, kit_id = _race(1, ids, D("4"))
    kit_id["id"] = kit.id
    threads = [threading.Thread(target=worker, args=(i,)) for i in ids]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert all(r.ok for r in results.values())
    db.rollback()
    assert db.get(ExceptionMemory, 1).times_used == 2  # no lost update
    assert sum(u.quantity for u in _usages(db, 1) if u.status == "active") == D("8")
