"""Phase 6 hardening: races between reviewer actions, fail-closed decisions, draft staleness, queue ordering."""
from __future__ import annotations

from decimal import Decimal as D

import pytest
from sqlalchemy import func, select

from app.models import HumanReview, Invoice, InvoiceCheck, PoAllocation, ReviewTask, User, VendorCommunication
from app.services import config_service, review_service
from app.services.review_service import ReviewError
from app.workflow import orchestrator
from tests.conftest import sample

R_MEHTA = {"X-User-Token": "dev-reviewer-token"}


def _up(client, name):
    body = client.post("/api/invoices/upload", files={"file": (name, sample(name))}).json()
    return client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()["invoices"][0]


def _fresh(db):
    db.rollback()
    db.expire_all()


def _set(db, key, value):
    config_service.set_value(db, key, value, changed_by="admin", reason="test")
    db.commit()


def _user(db, username):
    return db.scalar(select(User).where(User.username == username))


def _task(db, invoice_id):
    _fresh(db)
    return db.scalar(select(ReviewTask).where(ReviewTask.invoice_id == invoice_id, ReviewTask.status.in_(("open", "in_progress"))))


# ---------------------------------------------------------------- 1. approve re-validates after claiming
def test_revocation_between_precheck_and_claim_blocks_approval(client, db, monkeypatch):
    """Memory revoked after approve()'s pre-checks but before it claims the invoice: must NOT approve."""
    _set(db, "approval.auto_approve_limit", "50000")
    inv = _up(client, "EC6a_vindhya_price_10500.pdf")
    assert inv["status"] == "PENDING" and inv["decision_codes"] == ["ABOVE_AUTO_APPROVAL_LIMIT"]
    from app.services.exception_memory import revoke

    real = config_service.snapshot
    fired = {}

    def snapshot_then_revoke(s):
        out = real(s)
        if not fired:
            fired["x"] = True
            revoke(1, actor="r.mehta", reason="contract amendment withdrawn mid-review")
        return out

    monkeypatch.setattr(review_service.config_service, "snapshot", snapshot_then_revoke)
    with pytest.raises(ReviewError) as e:
        review_service.approve(inv["id"], _user(db, "r.mehta"), "approved per contract amendment")
    # Revocation re-opened PRICE_VARIANCE — a finding this reviewer never saw open. Not silently widened:
    assert e.value.status_code == 409 and "PRICE_VARIANCE" in str(e.value)
    _fresh(db)
    assert db.get(Invoice, inv["id"]).status == "PENDING"


def test_grand_total_corrected_above_limit_between_precheck_and_claim(client, db, monkeypatch):
    """Authority is re-checked on the claimed row, not on a stale read."""
    _set(db, "approval.auto_approve_limit", "1000")
    inv = _up(client, "H1_sahyadri_SOS-1142.pdf")
    assert inv["status"] == "PENDING"
    real = config_service.snapshot

    def snapshot_then_change(s):
        out = real(s)
        from app.db.session import SessionLocal
        with SessionLocal() as other:
            other.get(Invoice, inv["id"]).grand_total = D("2500000.00")
            other.commit()
        return out

    monkeypatch.setattr(review_service.config_service, "snapshot", snapshot_then_change)
    with pytest.raises(ReviewError) as e:
        review_service.approve(inv["id"], _user(db, "a.iyer"), "looks fine to me")
    assert e.value.status_code in (403, 409)
    _fresh(db)
    assert db.get(Invoice, inv["id"]).status == "PENDING"


def test_concurrent_approve_and_reject_exactly_one_wins_and_state_is_consistent(client, db):
    """Approve and reject fired together: one wins, the other gets a clean 409 (never a 500, never both)."""
    import threading

    _set(db, "approval.auto_approve_limit", "1000")
    outcomes = set()
    for name in ("H1_sahyadri_SOS-1142.pdf", "H2_nilgiri_scanned.pdf", "EC4_indus_inv1_IPI-0411.pdf", "EC5_deccan_bundled_package.pdf"):
        inv = _up(client, name)
        assert inv["status"] == "PENDING"
        mehta, iyer = _user(db, "r.mehta"), _user(db, "a.iyer")
        barrier, res = threading.Barrier(2), {}

        def run(name, fn):
            barrier.wait()
            try:
                res[name] = fn()["status"]
            except ReviewError as exc:
                res[name] = exc.status_code

        ts = [threading.Thread(target=run, args=("approve", lambda: review_service.approve(inv["id"], mehta, "ok to pay"))),
              threading.Thread(target=run, args=("reject", lambda: review_service.reject(inv["id"], iyer, "do not pay")))]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert sorted(map(str, res.values())) in (["409", "APPROVED"], ["409", "REJECTED"]), res
        _fresh(db)
        i = db.get(Invoice, inv["id"])
        alloc = db.scalar(select(PoAllocation.status).where(PoAllocation.invoice_id == i.id))
        assert (i.status, alloc) in (("APPROVED", "committed"), ("REJECTED", "released")), (i.status, alloc)
        assert db.scalar(select(func.count()).select_from(HumanReview).where(HumanReview.invoice_id == i.id)) == 1
        outcomes.add(i.status)


# ---------------------------------------------------------------- 2. processing errors are reviewable and fail closed
def test_processing_error_creates_review_task_and_never_auto_approves(client, db, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("simulated GRN service outage")

    monkeypatch.setitem(orchestrator.INVOICE_STAGE_FNS, "grn_match", boom)
    inv = _up(client, "H1_sahyadri_SOS-1142.pdf")
    assert inv["status"] == "PENDING" and inv["decision_codes"] == ["PROCESSING_ERROR"]  # no misleading policy noise
    t = _task(db, inv["id"])
    assert t is not None and t.task_type == "PROCESSING_ERROR"   # visible in the review queue
    assert db.get(Invoice, inv["id"]).decision_report["status"] == "PENDING"
    monkeypatch.undo()
    r = client.post(f"/api/invoices/{inv['id']}/decision", headers=R_MEHTA).json()
    assert r["status"] == "PENDING" and "PROCESSING_ERROR" in r["codes"]


def test_decision_never_approves_when_a_stage_did_not_run(client, db):
    """Fail closed: evidence from a stage that never ran is not 'no findings'."""
    _set(db, "approval.auto_approve_limit", "1000")
    inv = _up(client, "H1_sahyadri_SOS-1142.pdf")
    _fresh(db)
    i = db.get(Invoice, inv["id"])
    i.pipeline = [dict(s, status="skipped") if s["key"] == "grn_match" else s for s in i.pipeline]
    for c in db.scalars(select(InvoiceCheck).where(InvoiceCheck.invoice_id == i.id, InvoiceCheck.stage == "grn_match")):
        db.delete(c)
    _set(db, "approval.auto_approve_limit", "500000")
    r = client.post(f"/api/invoices/{inv['id']}/decision", headers=R_MEHTA).json()
    assert r["status"] == "PENDING" and "PIPELINE_INCOMPLETE" in r["codes"]


# ---------------------------------------------------------------- 3. vendor drafts stay truthful
def test_stale_vendor_draft_is_discarded_when_vendor_no_longer_needs_to_act(client, db):
    _set(db, "approval.auto_approve_limit", "1000")
    inv = _up(client, "EC2_kaveri_missing_fields.pdf")
    t = _task(db, inv["id"])
    r = client.post(f"/api/reviews/{t.id}/correct-fields", headers=R_MEHTA, json={
        "corrections": {"invoice_number": "KL/26-27/0388", "po_number": "PO-2026-0701"},
        "reason": "confirmed with vendor by phone"}).json()
    assert r["status"] == "PENDING" and r["decision_codes"] == ["ABOVE_AUTO_APPROVAL_LIMIT"]
    _fresh(db)
    drafts = db.scalars(select(VendorCommunication).where(VendorCommunication.invoice_id == inv["id"],
                                                          VendorCommunication.status == "draft")).all()
    assert drafts == []  # nothing left asking the vendor for fields that are now present


def test_reviewer_message_and_edits_survive_a_redecision(client, db):
    inv = _up(client, "EC7_sahyadri_wrong_gst.pdf")
    t = _task(db, inv["id"])
    client.post(f"/api/reviews/{t.id}/request-information", headers=R_MEHTA,
                json={"message": "Please also confirm your new bank details in writing."})
    _fresh(db)
    d = db.scalar(select(VendorCommunication).where(VendorCommunication.invoice_id == inv["id"], VendorCommunication.status == "draft"))
    client.patch(f"/api/communications/{d.id}", headers=R_MEHTA, json={"subject": "Edited by reviewer"})
    client.post(f"/api/invoices/{inv['id']}/decision", headers=R_MEHTA)
    _fresh(db)
    d = db.get(VendorCommunication, d.id)
    assert d.status == "draft" and d.subject == "Edited by reviewer" and "bank details" in d.body


# ---------------------------------------------------------------- 4. queue ordering and payment holds
def test_review_queue_lists_high_priority_first(client, db):
    _up(client, "EC6b_vindhya_price_10800.pdf")
    _up(client, "EC7_sahyadri_wrong_gst.pdf")
    _fresh(db)
    tasks = db.scalars(select(ReviewTask)).all()
    tasks[0].priority, tasks[1].priority = "medium", "high"
    db.commit()
    items = client.get("/api/reviews").json()["items"]
    assert [i["priority"] for i in items] == ["high", "medium"]


def test_payment_queue_flags_invoice_whose_memory_was_revoked_after_approval(client, db):
    inv = _up(client, "EC6a_vindhya_price_10500.pdf")
    assert inv["status"] == "APPROVED"
    client.post("/api/exceptions/1/revoke", json={"reason": "CA-2026-014 found to be unsigned"}, headers=R_MEHTA)
    q = client.get("/api/payments/queue").json()
    item = next(x for x in q["items"] if x["id"] == inv["id"])
    assert item["hold"] is True and "EXM-0001" in item["hold_reason"]
    assert q["on_hold"] == 1

