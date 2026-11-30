"""Phase 8: database integrity after the whole demo set, security controls, and concurrent submissions
with real background workers (production execution mode, not the inline mode the other tests use)."""
from __future__ import annotations

import threading
import time
from collections import defaultdict
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.core.config import get_settings
from app.core.security import hash_token
from app.models import (AuditLog, ExceptionMemory, ExceptionMemoryUsage, Invoice, InvoiceCheck, InvoiceDocument, PoAllocation,
                        ProcessingJob, PurchaseOrder, ReviewTask, User)
from tests.conftest import sample

R_MEHTA = {"X-User-Token": "dev-reviewer-token"}
CLERK = {"X-User-Token": "dev-clerk-token"}
AUDITOR = {"X-User-Token": "dev-auditor-token"}
DEMO_SET = ["H1_sahyadri_SOS-1142.pdf", "H2_nilgiri_scanned.pdf", "EC1_unreadable_scan.jpg", "EC2_kaveri_missing_fields.pdf",
            "EC3a_sahyadri_resent_scan.jpg", "EC3b_sahyadri_SOS-1143.pdf", "EC4_indus_inv1_IPI-0411.pdf", "EC4_indus_inv2_IPI-0457.pdf",
            "EC3c_indus_reissued_IPI-0412.pdf", "EC4_indus_inv3_IPI-0502.pdf", "EC5_deccan_bundled_package.pdf",
            "EC6a_vindhya_price_10500.pdf", "EC6b_vindhya_price_10800.pdf", "EC7_sahyadri_wrong_gst.pdf", "X1_ganga_blocked_vendor.pdf",
            "X2_deccan_partial_delivery.pdf", "M1_sahyadri_hsn_unknown.pdf", "EC8_password_protected.pdf", "EC8_corrupted.pdf"]
DONE = ("completed", "completed_with_errors", "failed", "rejected")


def _upload(client, name, headers=None):
    return client.post("/api/invoices/upload", files={"file": (name, sample(name))}, headers=headers or {})


# =============================================================== database integrity
def test_database_integrity_after_the_full_demo_set(client, db):
    for n in DEMO_SET:
        _upload(client, n)
    db.rollback(); db.expire_all()
    conn = db.connection()
    assert conn.execute(text("PRAGMA integrity_check")).scalar() == "ok"
    assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []

    invoices = db.scalars(select(Invoice)).all()
    assert len(invoices) >= 17
    for inv in invoices:
        assert db.get(InvoiceDocument, inv.document_id) is not None and db.get(ProcessingJob, inv.job_id) is not None
        assert inv.status in ("APPROVED", "PENDING", "REJECTED"), (inv.public_id, inv.status)  # nothing left PROCESSING
        assert inv.decision_report and inv.decision_report["status"] == inv.status
        assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.invoice_id == inv.id,
                                                                          AuditLog.event_type == "decision_made")) >= 1
        open_tasks = db.scalars(select(ReviewTask).where(ReviewTask.invoice_id == inv.id, ReviewTask.status.in_(("open", "in_progress")),
                                                         ReviewTask.task_type != "MEMORY_REVOKED_AFTER_FINAL")).all()
        if inv.status == "PENDING":
            assert len(open_tasks) == 1, inv.public_id                      # every pending invoice is in the review queue, once
        else:
            assert open_tasks == [], inv.public_id                          # final invoices hold no review task
        alloc = db.scalar(select(PoAllocation).where(PoAllocation.invoice_id == inv.id))
        if inv.status == "APPROVED" and alloc is not None:
            assert alloc.status == "committed", inv.public_id
        if inv.status == "REJECTED":
            assert inv.payable_key is None and (alloc is None or alloc.status == "released"), inv.public_id
        assert inv.status != "APPROVED" or not inv.decision_codes           # approved means nothing open

    # money is stored exactly (decimal text), never as binary floats
    raw = conn.execute(text("SELECT grand_total FROM invoices WHERE grand_total IS NOT NULL LIMIT 5")).scalars().all()
    assert raw and all(isinstance(v, str) and "." in v for v in raw)

    # no PO is ever allocated beyond its value, measured as the application decides it: quantities × PO prices
    # (an approved price variance legitimately makes the invoice's own amount exceed the PO value)
    held = defaultdict(lambda: D("0"))
    for a in db.scalars(select(PoAllocation).where(PoAllocation.status.in_(("reserved", "committed")))):
        prices = {it.id: it.unit_price for it in db.get(PurchaseOrder, a.po_id).items}
        held[a.po_id] += sum((D(q) * prices[int(i)] for i, q in a.line_quantities.items()), D("0"))
    for po_id, amount in held.items():
        assert amount <= db.get(PurchaseOrder, po_id).taxable_total, (po_id, amount)
    rec = client.get(f"/api/invoices/{next(i.id for i in invoices if i.invoice_number == 'VEW/26-27/0231')}/reconciliation").json()
    a = next(x for x in rec["po"]["allocations"] if x["invoice_number"] == "VEW/26-27/0231")
    assert (a["amount"], a["amount_at_po_price"]) == ("51000.00", "49000.00")  # both shown, correctly labelled

    # one payable invoice per (vendor, invoice number, financial year)
    keys = db.execute(select(Invoice.payable_key, func.count()).where(Invoice.payable_key.is_not(None))
                      .group_by(Invoice.payable_key).having(func.count() > 1)).all()
    assert keys == []

    # exception-memory counters agree with the usage ledger
    for m in db.scalars(select(ExceptionMemory)):
        active = db.scalar(select(func.count()).select_from(ExceptionMemoryUsage).where(
            ExceptionMemoryUsage.memory_id == m.id, ExceptionMemoryUsage.status.in_(("active", "final_flagged"))))
        assert m.times_used == active, (m.id, m.times_used, active)

    # every check belongs to an invoice; rejected uploads created no invoice
    assert db.scalar(select(func.count()).select_from(InvoiceCheck).where(InvoiceCheck.invoice_id.not_in(select(Invoice.id)))) == 0
    rejected_docs = db.scalars(select(InvoiceDocument.id).where(InvoiceDocument.validation_status == "rejected")).all()
    assert len(rejected_docs) == 2
    assert db.scalar(select(func.count()).select_from(Invoice).where(Invoice.document_id.in_(rejected_docs))) == 0


# =============================================================== security
def test_authentication_required_mode(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "require_auth", True)
    assert client.get("/api/invoices").status_code == 401
    assert client.get("/api/invoices", headers={"X-User-Token": "not-a-real-token"}).status_code == 401
    assert client.get("/api/invoices", headers=CLERK).status_code == 200
    assert client.get("/api/dev/personas").status_code == 404           # no token list when auth is required


@pytest.mark.parametrize("method,path,body,headers", [
    ("post", "/api/invoices/upload", None, AUDITOR),                    # viewer cannot upload
    ("post", "/api/reviews/1/approve", {"reason": "clerk approving"}, CLERK),
    ("post", "/api/reviews/1/release-hold", {"reason": "clerk releasing"}, CLERK),
    ("put", "/api/config/approval.auto_approve_limit", {"value": "99999999", "reason": "raise it"}, R_MEHTA),
    ("post", "/api/demo/reset", {}, R_MEHTA),
    ("post", "/api/exceptions/1/revoke", {"reason": "clerk revoking"}, CLERK),
    ("post", "/api/communications/1/approve", {}, CLERK),
])
def test_role_permissions_are_enforced_by_the_server(client, method, path, body, headers):
    if path.endswith("upload"):
        r = client.post(path, files={"file": ("H1.pdf", sample("H1_sahyadri_SOS-1142.pdf"))}, headers=headers)
    else:
        r = getattr(client, method)(path, json=body, headers=headers)
    assert r.status_code == 403, (path, r.status_code, r.text[:120])


def test_tokens_are_stored_hashed_and_secrets_never_returned(client, db, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "groq_api_key", "gsk_TEST_SECRET_VALUE_123")
    monkeypatch.setattr(s, "gemini_api_key", "AIza_TEST_SECRET_VALUE_456")
    for u in db.scalars(select(User)):
        assert u.api_token_hash and len(u.api_token_hash) == 64 and "dev-" not in u.api_token_hash
    assert db.scalar(select(User).where(User.username == "r.mehta")).api_token_hash == hash_token("dev-reviewer-token")
    for path in ("/api/health", "/api/llm/status", "/api/config", "/api/me", "/api/company"):
        body = client.get(path).text
        assert "TEST_SECRET" not in body, path


def test_search_input_is_parameterised(client):
    _upload(client, "H1_sahyadri_SOS-1142.pdf")
    for q in ("' OR 1=1 --", "%' UNION SELECT api_token_hash FROM users --", "\" ; DROP TABLE invoices; --"):
        r = client.get("/api/invoices", params={"q": q})
        assert r.status_code == 200 and r.json()["total"] == 0, q
    assert client.get("/api/invoices").json()["total"] == 1                # table intact


def test_stored_files_cannot_escape_storage_and_rejected_uploads_are_never_served(client, db):
    ok = _upload(client, "H1_sahyadri_SOS-1142.pdf").json()
    r = client.get(f"/api/documents/{ok['document']['id']}/file")
    assert r.status_code == 200 and r.headers["x-content-type-options"] == "nosniff"
    bad = _upload(client, "EC8_password_protected.pdf").json()
    assert client.get(f"/api/documents/{bad['document']['id']}/file").status_code == 404   # quarantined, never served
    doc = db.get(InvoiceDocument, ok["document"]["id"])
    doc.storage_path = "../../backend/.env"                                 # tampered path
    db.commit()
    assert client.get(f"/api/documents/{doc.id}/file").status_code == 404


def test_spa_fallback_never_serves_files_outside_the_build(client):
    from pathlib import Path

    if not (Path(__file__).resolve().parents[2] / "frontend" / "dist" / "index.html").exists():
        pytest.skip("frontend not built")
    for p in ("/..%2f..%2fbackend%2f.env", "/%2e%2e/%2e%2e/backend/app/main.py", "/assets/..%2f..%2f..%2fbackend%2frequirements.txt"):
        r = client.get(p)
        assert "APN_" not in r.text and "fastapi" not in r.text.lower() and "def create_app" not in r.text, p


# =============================================================== concurrent submissions (real workers)
def _wait_all_done(client, n, timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        jobs = client.get("/api/jobs?limit=200").json()["items"]
        if len(jobs) >= n and all(j["status"] in DONE for j in jobs):
            return jobs
        time.sleep(0.5)
    raise AssertionError("jobs did not finish")


def test_concurrent_uploads_from_many_clients(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "process_inline", False)
    names = ["H1_sahyadri_SOS-1142.pdf", "EC7_sahyadri_wrong_gst.pdf", "X1_ganga_blocked_vendor.pdf", "X2_deccan_partial_delivery.pdf",
             "EC6a_vindhya_price_10500.pdf", "M1_sahyadri_hsn_unknown.pdf", "EC2_kaveri_missing_fields.pdf", "EC8_corrupted.pdf"]
    codes: dict[str, int] = {}
    barrier = threading.Barrier(len(names))

    def go(n):
        c = TestClient(client.app)
        barrier.wait()
        codes[n] = _upload(c, n).status_code

    ts = [threading.Thread(target=go, args=(n,)) for n in names]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert all(codes[n] == 202 for n in names if n != "EC8_corrupted.pdf"), codes
    assert codes["EC8_corrupted.pdf"] == 422
    jobs = _wait_all_done(client, len(names))
    by_file = {j["document"]["filename"]: j for j in jobs}
    assert by_file["H1_sahyadri_SOS-1142.pdf"]["invoices"][0]["status"] == "APPROVED"
    assert by_file["X1_ganga_blocked_vendor.pdf"]["invoices"][0]["status"] == "REJECTED"
    assert by_file["M1_sahyadri_hsn_unknown.pdf"]["invoices"][0]["status"] == "PENDING"
    assert not [j for j in jobs if j["status"] == "failed"], [j["document"]["filename"] for j in jobs if j["status"] == "failed"]


def test_concurrent_invoices_against_one_po_never_overallocate(client, db, monkeypatch):
    """EC-4's three invoices (₹40k + ₹35k + ₹40k against a ₹1,00,000 PO) submitted at the same moment:
    whatever the order, the PO is never allocated beyond its value and exactly one invoice is held as overbilled."""
    monkeypatch.setattr(get_settings(), "process_inline", False)
    names = ["EC4_indus_inv1_IPI-0411.pdf", "EC4_indus_inv2_IPI-0457.pdf", "EC4_indus_inv3_IPI-0502.pdf"]
    barrier = threading.Barrier(len(names))

    def go(n):
        c = TestClient(client.app)
        barrier.wait()
        assert _upload(c, n).status_code == 202

    ts = [threading.Thread(target=go, args=(n,)) for n in names]
    [t.start() for t in ts]
    [t.join() for t in ts]
    _wait_all_done(client, 3)
    db.rollback(); db.expire_all()
    po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number == "PO-2026-0501"))
    prices = {it.id: it.unit_price for it in po.items}
    held = sum((D(q) * prices[int(i)] for a in db.scalars(select(PoAllocation).where(PoAllocation.po_id == po.id,
                PoAllocation.status.in_(("reserved", "committed")))) for i, q in a.line_quantities.items()), D("0"))
    assert held <= po.taxable_total, held
    invs = db.scalars(select(Invoice).where(Invoice.po_number == "PO-2026-0501")).all()
    statuses = sorted(i.status for i in invs)
    assert statuses == ["APPROVED", "APPROVED", "PENDING"], statuses
    pending = next(i for i in invs if i.status == "PENDING")
    assert "PO_OVERBILLED" in pending.decision_codes
