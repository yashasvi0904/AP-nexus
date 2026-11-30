"""Regression tests: release of reservations/memory uses on processing failure (Fix 1) and
revocation vs. usage-claim synchronisation (Fix 2)."""
from __future__ import annotations

import threading
from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import func, select

from app.models import AuditLog, ExceptionMemory, ExceptionMemoryUsage, Invoice, InvoiceCheck, PoAllocation, ReviewTask
from app.repositories.memory_usage_repo import claim
from app.services import exception_memory as em
from app.services.exception_memory import revoke
from app.services.failure_cleanup import release_invoice_effects
from app.workflow import orchestrator
from tests.conftest import sample
from tests.test_memory_governance import _bare_invoices, _kit


def _up(client, name):
    body = client.post("/api/invoices/upload", files={"file": (name, sample(name))}).json()
    return body, client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()


def _fresh(db):
    db.rollback()
    db.expire_all()


@pytest.fixture
def crash_after_claim(monkeypatch):
    """Crash right after the memory use is committed to the ledger, before the invoice is marked resolved."""
    real = em.audit.record

    def boom(db, event_type, *a, **kw):
        if event_type == "memory_applied":
            raise RuntimeError("simulated crash after memory claim")
        return real(db, event_type, *a, **kw)

    monkeypatch.setattr(em.audit, "record", boom)


# ============================================================ FIX 1 — failure clean-up
def test_crash_after_claim_releases_memory_use_and_po_reservation(client, db, crash_after_claim):
    body, snap = _up(client, "EC6a_vindhya_price_10500.pdf")
    assert snap["job"]["status"] == "completed_with_errors"
    inv_id = snap["invoices"][0]["id"]
    _fresh(db)
    inv = db.get(Invoice, inv_id)
    # PROCESSING_ERROR plus the genuine finding from the stages that did run (the memory use was rolled back)
    assert inv.status == "PENDING" and inv.decision_codes == ["PRICE_VARIANCE", "PROCESSING_ERROR"]
    assert db.scalar(select(ReviewTask).where(ReviewTask.invoice_id == inv_id, ReviewTask.status == "open")) is not None
    assert {s["key"]: s["status"] for s in inv.pipeline}["exceptions"] == "failed"
    uses = db.scalars(select(ExceptionMemoryUsage).where(ExceptionMemoryUsage.invoice_id == inv_id)).all()
    assert [u.status for u in uses] == ["released"] and "processing failed" in uses[0].note  # history kept
    assert db.scalar(select(PoAllocation.status).where(PoAllocation.invoice_id == inv_id)) == "released"
    assert db.get(ExceptionMemory, 1).times_used == 0
    var = db.scalar(select(InvoiceCheck).where(InvoiceCheck.invoice_id == inv_id, InvoiceCheck.finding_code == "PRICE_VARIANCE"))
    assert var.resolved_by is None  # never marked resolved by a use that was rolled back
    ev = db.scalar(select(AuditLog).where(AuditLog.event_type == "invoice_effects_released", AuditLog.invoice_id == inv_id))
    assert ev.data["memory_uses_released"] == 1 and ev.data["allocations_released"] == 1


def test_cleanup_is_idempotent_and_retry_works(client, db, crash_after_claim, monkeypatch):
    _, snap = _up(client, "EC6a_vindhya_price_10500.pdf")
    inv_id = snap["invoices"][0]["id"]
    again = release_invoice_effects([inv_id], reason="repeat")  # double release must be a no-op
    assert again == {inv_id: {"memory_uses_released": 0, "allocations_released": 0}}
    _fresh(db)
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.event_type == "invoice_effects_released")) == 1
    monkeypatch.undo()  # the "crash" is fixed; re-process
    r = client.post(f"/api/invoices/{inv_id}/retry-extraction", json={"reason": "retry after failure"})
    new = client.get(f"/api/jobs/{r.json()['job_id']}/snapshot").json()["invoices"][0]
    assert new["decision_codes"] == []
    _fresh(db)
    assert db.get(ExceptionMemory, 1).times_used == 1  # counted once, not twice
    statuses = sorted(u.status for u in db.scalars(select(ExceptionMemoryUsage).where(ExceptionMemoryUsage.memory_id == 1)))
    assert statuses == ["active", "released"]
    allocs = {a.invoice_id: a.status for a in db.scalars(select(PoAllocation))}
    assert allocs == {inv_id: "released", new["id"]: "committed"}  # held exactly once (approved → committed)


def test_cleanup_never_touches_another_invoice(client, db, crash_after_claim):
    _, ok = _up(client, "H1_sahyadri_SOS-1142.pdf")
    _, bad = _up(client, "EC6a_vindhya_price_10500.pdf")
    _fresh(db)
    assert db.scalar(select(PoAllocation.status).where(PoAllocation.invoice_id == ok["invoices"][0]["id"])) == "committed"
    assert db.scalar(select(PoAllocation.status).where(PoAllocation.invoice_id == bad["invoices"][0]["id"])) == "released"


def test_job_level_failure_never_releases_a_completed_invoice(client, db, monkeypatch):
    """A failure outside the per-invoice isolation (job completion) goes to the job-level handler, which only
    touches invoices left incomplete — an invoice already decided keeps its outcome and committed reservation."""
    real = orchestrator._complete
    state = {"raised": False}

    def failing_complete(ctx, status):
        if not state["raised"]:
            state["raised"] = True
            raise RuntimeError("simulated job-level failure")
        return real(ctx, status)

    monkeypatch.setattr(orchestrator, "_complete", failing_complete)
    _, snap = _up(client, "EC6a_vindhya_price_10500.pdf")
    assert snap["job"]["status"] == "failed"
    inv_id = snap["invoices"][0]["id"]
    _fresh(db)
    assert db.get(Invoice, inv_id).status == "APPROVED"
    assert db.scalar(select(PoAllocation.status).where(PoAllocation.invoice_id == inv_id)) == "committed"
    assert db.get(ExceptionMemory, 1).times_used == 1
    assert db.scalar(select(ExceptionMemoryUsage.status).where(ExceptionMemoryUsage.invoice_id == inv_id)) == "active"


# ============================================================ FIX 2 — revoke vs claim
def _record(db, **kw) -> int:
    base = db.get(ExceptionMemory, 1)
    m = ExceptionMemory(exception_type="PRICE_VARIANCE", vendor_id=base.vendor_id, item_code="VEW-HPK-200", currency="INR",
                        original_values={}, approved_values={"unit_price": "10500"}, resolution="APPROVE", reason="race test",
                        reviewer="r.mehta", approved_at=base.approved_at, valid_from=date(2026, 8, 1),
                        valid_to=date(2027, 3, 31), reusable=True, scope={"max_unit_price": "10500"}, status="active",
                        origin="review", **kw)
    db.add(m)
    db.commit()
    return m.id


def _one_invoice(db, public_id: str) -> int:
    from app.models import InvoiceDocument

    doc = InvoiceDocument(original_filename="r.pdf", safe_filename="r.pdf", sha256="r" * 64, file_size=1, validation_status="accepted")
    db.add(doc)
    db.flush()
    inv = Invoice(public_id=public_id, document_id=doc.id, status="PROCESSING", pipeline=[], decision_codes=[])
    db.add(inv)
    db.commit()
    return inv.id


def _active_on(db, memory_id):
    _fresh(db)
    return db.scalar(select(func.count()).select_from(ExceptionMemoryUsage)
                     .where(ExceptionMemoryUsage.memory_id == memory_id, ExceptionMemoryUsage.status == "active"))


def test_claim_then_revoke_sees_the_usage(db):
    kit = _kit(db)
    mid = _record(db)
    (inv,) = _bare_invoices(db, 1)
    assert claim(mid, inv, None, kit.id, D("4"), D("10500"), D("10000")).ok
    out = revoke(mid, actor="r.mehta", reason="withdrawn")
    assert out["reopened_invoices"] == ["APN-G-0"]
    assert _active_on(db, mid) == 0
    assert db.scalar(select(ExceptionMemoryUsage.status).where(ExceptionMemoryUsage.memory_id == mid)) == "invalidated"


def test_revoke_then_claim_is_rejected(db):
    kit = _kit(db)
    mid = _record(db)
    (inv,) = _bare_invoices(db, 1)
    revoke(mid, actor="r.mehta", reason="withdrawn")
    out = claim(mid, inv, None, kit.id, D("4"), D("10500"), D("10000"))
    assert not out.ok and "revoked" in out.reason
    assert _active_on(db, mid) == 0


def test_concurrent_claim_and_revoke_never_leave_active_usage_on_revoked_record(db):
    kit = _kit(db)
    orders = set()
    for round_no in range(6):
        mid = _record(db)
        inv = _one_invoice(db, f"APN-RACE-{round_no}")
        barrier = threading.Barrier(2)
        res = {}

        def do_claim():
            barrier.wait()
            res["claim"] = claim(mid, inv, None, kit.id, D("4"), D("10500"), D("10000"))

        def do_revoke():
            barrier.wait()
            res["revoke"] = revoke(mid, actor="r.mehta", reason=f"race {round_no}")

        threads = [threading.Thread(target=do_claim), threading.Thread(target=do_revoke)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert _active_on(db, mid) == 0, f"round {round_no}: active usage on a revoked record"
        orders.add("claim-first" if res["claim"].ok else "revoke-first")
        if res["claim"].ok:  # claim won the lock → revocation must have seen and invalidated it
            assert res["revoke"]["reopened_invoices"] == [f"APN-RACE-{round_no}"]
    assert orders  # at least one interleaving observed; both outcomes are covered deterministically above
