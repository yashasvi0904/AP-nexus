"""Phase 6: decision engine lifecycle, reviewer actions, vendor communications, payment queue, dashboard."""
from __future__ import annotations

import threading
from decimal import Decimal as D

from sqlalchemy import func, select

from app.models import (AuditLog, ExceptionMemory, HumanReview, Invoice, InvoiceCheck, PoAllocation, ReviewTask,
                        VendorCommunication)
from app.services import config_service
from app.workflow import orchestrator
from tests.conftest import ADMIN, CLERK, sample

R_MEHTA = {"X-User-Token": "dev-reviewer-token"}    # approval limit ₹10,00,000
A_IYER = {"X-User-Token": "dev-reviewer2-token"}    # approval limit ₹1,00,000


def _up(client, name):
    body = client.post("/api/invoices/upload", files={"file": (name, sample(name))}).json()
    return client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()["invoices"][0]


def _fresh(db):
    db.rollback()
    db.expire_all()


def _set(db, key, value):
    config_service.set_value(db, key, value, changed_by="admin", reason="test")
    db.commit()


def _task(db, invoice_id):
    _fresh(db)
    return db.scalar(select(ReviewTask).where(ReviewTask.invoice_id == invoice_id).order_by(ReviewTask.id.desc()))


def _alloc(db, invoice_id):
    _fresh(db)
    return db.scalar(select(PoAllocation.status).where(PoAllocation.invoice_id == invoice_id))


# ============================================================ automatic outcomes
def test_clean_invoice_approved_committed_and_queued(client, db):
    inv = _up(client, "H1_sahyadri_SOS-1142.pdf")
    assert inv["status"] == "APPROVED" and inv["decision_codes"] == []
    assert _alloc(db, inv["id"]) == "committed"
    d = client.get(f"/api/invoices/{inv['id']}/decision").json()
    rep = d["report"]
    assert rep["status"] == "APPROVED" and rep["matched"]["po"] == "PO-2026-0101" and rep["summary"]["failed"] == 0
    assert d["explanation"].startswith("Approved: invoice SOS/26-27/1142") and "payment queue" in d["recommended_action"]
    q = client.get("/api/payments/queue").json()
    assert q["count"] == 1 and q["items"][0]["public_id"] == inv["public_id"] and "never executes payments" in q["note"]
    assert _task(db, inv["id"]) is None


def test_blocked_vendor_rejected_and_everything_released(client, db):
    inv = _up(client, "X1_ganga_blocked_vendor.pdf")
    assert inv["status"] == "REJECTED" and inv["decision_codes"] == ["VENDOR_BLOCKED"]
    assert _alloc(db, inv["id"]) == "released"
    i = db.get(Invoice, inv["id"])
    assert i.payable_key is None  # a corrected resubmission must not be blocked as a duplicate
    draft = db.scalar(select(VendorCommunication).where(VendorCommunication.invoice_id == inv["id"]))
    assert draft.status == "draft" and "not accepted for payment" in draft.subject and "blocked" in draft.body


def test_pending_creates_task_and_vendor_draft(client, db):
    inv = _up(client, "EC7_sahyadri_wrong_gst.pdf")
    assert inv["status"] == "PENDING" and inv["decision_codes"] == ["TAX_TYPE_MISMATCH"]
    t = _task(db, inv["id"])
    assert t.status == "open" and t.task_type == "TAX_TYPE_MISMATCH" and "Obtain a corrected tax invoice" in t.required_actions
    draft = db.scalar(select(VendorCommunication).where(VendorCommunication.invoice_id == inv["id"]))
    assert draft.recipient == "billing@sahyadri-office.example" and "SOS/26-27/1171" in draft.body
    assert "corrected tax invoice" in draft.body and "Not sent automatically" in draft.body


def test_incomplete_and_unreadable_are_finalised_with_specific_asks(client, db):
    ec2 = _up(client, "EC2_kaveri_missing_fields.pdf")
    i = db.get(Invoice, ec2["id"])
    assert i.status == "PENDING" and "Invoice number" in i.recommended_action
    body = db.scalar(select(VendorCommunication.body).where(VendorCommunication.invoice_id == ec2["id"]))
    assert "missing mandatory details (Invoice number)" in body
    ec1 = _up(client, "EC1_unreadable_scan.jpg")
    t = _task(db, ec1["id"])
    assert t.task_type == "UNREADABLE_DOCUMENT"
    body = db.scalar(select(VendorCommunication.body).where(VendorCommunication.invoice_id == ec1["id"]))
    assert "clear, legible copy" in body and "Dear Sir/Madam" in body  # vendor unknown → reviewer must address it


def test_above_auto_approval_limit_needs_a_reviewer_with_authority(client, db):
    _set(db, "approval.auto_approve_limit", "50000")
    inv = _up(client, "H1_sahyadri_SOS-1142.pdf")  # ₹84,134
    assert inv["status"] == "PENDING" and inv["decision_codes"] == ["ABOVE_AUTO_APPROVAL_LIMIT"]
    t = _task(db, inv["id"])
    assert t.assigned_to == "a.iyer"  # lowest approval limit that covers the amount
    assert _alloc(db, inv["id"]) == "reserved"
    r = client.post(f"/api/reviews/{t.id}/approve", json={"reason": "Checked against PO and GRN"}, headers=A_IYER)
    assert r.status_code == 200 and r.json()["overridden"] == ["ABOVE_AUTO_APPROVAL_LIMIT"]
    assert _alloc(db, inv["id"]) == "committed"


def test_overbilling_policy_can_reject(client, db):
    _set(db, "po.overbilling_action", "reject")
    _up(client, "EC4_indus_inv1_IPI-0411.pdf")
    _up(client, "EC4_indus_inv2_IPI-0457.pdf")
    inv3 = _up(client, "EC4_indus_inv3_IPI-0502.pdf")
    assert inv3["status"] == "REJECTED" and inv3["decision_codes"] == ["PO_OVERBILLED"]


# ============================================================ reviewer actions
def test_reviewer_approves_price_variance_with_reason(client, db):
    inv = _up(client, "EC6b_vindhya_price_10800.pdf")
    t = _task(db, inv["id"])
    assert client.post(f"/api/reviews/{t.id}/approve", json={"reason": "ok"}, headers=R_MEHTA).status_code == 422  # reason too short
    r = client.post(f"/api/reviews/{t.id}/approve", json={"reason": "Vendor email confirms new rate card RC-2027"}, headers=R_MEHTA)
    assert r.status_code == 200
    _fresh(db)
    i = db.get(Invoice, inv["id"])
    assert i.status == "APPROVED" and i.decided_by == "r.mehta" and "Approved by Ritu Mehta" in i.explanation
    var = db.scalar(select(InvoiceCheck).where(InvoiceCheck.invoice_id == i.id, InvoiceCheck.finding_code == "PRICE_VARIANCE"))
    assert var.result == "warn" and var.resolved_by == f"review:{r.json()['review_id']}"  # evidence kept, override recorded
    hr = db.get(HumanReview, r.json()["review_id"])
    assert hr.system_status == "PENDING" and hr.system_codes == ["PRICE_VARIANCE"] and hr.final_status == "APPROVED"
    assert _task(db, inv["id"]).status == "resolved"
    assert db.scalar(select(VendorCommunication.status).where(VendorCommunication.invoice_id == i.id)) == "discarded"


def test_blocking_findings_cannot_be_approved(client, db):
    _up(client, "EC4_indus_inv1_IPI-0411.pdf")
    _up(client, "EC4_indus_inv2_IPI-0457.pdf")
    inv3 = _up(client, "EC4_indus_inv3_IPI-0502.pdf")
    r = client.post(f"/api/reviews/{_task(db, inv3['id']).id}/approve", json={"reason": "please pay"}, headers=ADMIN)
    assert r.status_code == 409 and "PO_OVERBILLED" in r.json()["detail"] and "credit note" in r.json()["detail"]
    x2 = _up(client, "X2_deccan_partial_delivery.pdf")
    r = client.post(f"/api/reviews/{_task(db, x2['id']).id}/approve", json={"reason": "please pay"}, headers=ADMIN)
    assert r.status_code == 409 and "QTY_OVER_RECEIVED" in r.json()["detail"]


def test_approval_authority_is_enforced_and_audited(client, db):
    _set(db, "approval.auto_approve_limit", "50000")
    inv = _up(client, "EC5_deccan_bundled_package.pdf")  # ₹4,72,000
    t = _task(db, inv["id"])
    r = client.post(f"/api/reviews/{t.id}/approve", json={"reason": "bundle verified"}, headers=A_IYER)
    assert r.status_code == 403 and "exceeds your approval limit" in r.json()["detail"]
    _fresh(db)
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.event_type == "review_denied")) == 1
    assert client.post(f"/api/reviews/{t.id}/approve", json={"reason": "bundle verified"}, headers=CLERK).status_code == 403
    assert client.post(f"/api/reviews/{t.id}/approve", json={"reason": "bundle verified"}, headers=R_MEHTA).status_code == 200


def test_reviewer_rejects_and_releases(client, db):
    inv = _up(client, "X2_deccan_partial_delivery.pdf")
    assert _alloc(db, inv["id"]) == "reserved"
    t = _task(db, inv["id"])
    r = client.post(f"/api/reviews/{t.id}/reject", json={"reason": "Vendor billed undelivered printers; re-bill on delivery"},
                    headers=R_MEHTA)
    assert r.status_code == 200
    _fresh(db)
    assert db.get(Invoice, inv["id"]).status == "REJECTED" and _alloc(db, inv["id"]) == "released"
    drafts = db.scalars(select(VendorCommunication).where(VendorCommunication.invoice_id == inv["id"])
                        .order_by(VendorCommunication.id)).all()
    # the earlier "information needed" draft is retired; the rejection is a draft of its own
    assert [(d.facts["kind"], d.status) for d in drafts] == [("request", "discarded"), ("rejection", "draft")]
    draft = drafts[-1]
    assert "not accepted" in draft.subject and "re-bill on delivery" in draft.body
    assert client.post(f"/api/reviews/{t.id}/reject", json={"reason": "again please"}, headers=R_MEHTA).status_code == 409


def test_request_information_updates_draft_and_task(client, db):
    inv = _up(client, "EC7_sahyadri_wrong_gst.pdf")
    t = _task(db, inv["id"])
    r = client.post(f"/api/reviews/{t.id}/request-information", json={"message": "Please re-issue with CGST + SGST"}, headers=CLERK)
    assert r.status_code == 200
    _fresh(db)
    assert db.get(Invoice, inv["id"]).status == "PENDING" and _task(db, inv["id"]).status == "in_progress"
    c = db.get(VendorCommunication, r.json()["communication_id"])
    assert "Please re-issue with CGST + SGST" in c.body and c.status == "draft"


def test_correct_fields_re_evaluates_to_approval(client, db):
    inv = _up(client, "EC2_kaveri_missing_fields.pdf")
    t = _task(db, inv["id"])
    bad = client.post(f"/api/reviews/{t.id}/correct-fields", json={"corrections": {"invoice_date": "31-02-2026"},
                                                                   "reason": "typo test"}, headers=R_MEHTA)
    assert bad.status_code == 400
    r = client.post(f"/api/reviews/{t.id}/correct-fields",
                    json={"corrections": {"invoice_number": "KL/26-27/0388", "po_number": "PO-2026-0701"},
                          "reason": "Vendor confirmed by email on 27 Nov"}, headers=R_MEHTA)
    assert r.status_code == 200 and r.json()["status"] == "APPROVED"
    changes = {c["field"]: (c["before"], c["after"]) for c in r.json()["changes"]}
    assert changes["invoice_number"] == (None, "KL/26-27/0388")
    _fresh(db)
    runs = sorted(set(db.scalars(select(InvoiceCheck.run_no).where(InvoiceCheck.invoice_id == inv["id"]))))
    assert runs == [1, 2]  # the first run's evidence is kept
    assert db.get(HumanReview, r.json()["review_id"]).final_status == "APPROVED"
    assert _alloc(db, inv["id"]) == "committed"
    latest = client.get(f"/api/invoices/{inv['id']}/checks").json()
    assert all(c["run_no"] == 2 for c in latest["checks"]) and latest["failed"] == 0


def test_concurrent_approvals_only_one_wins(client, db):
    inv = _up(client, "EC6b_vindhya_price_10800.pdf")
    t = _task(db, inv["id"])
    barrier = threading.Barrier(2)
    codes = []

    def go(headers):
        barrier.wait()
        codes.append(client.post(f"/api/reviews/{t.id}/approve", json={"reason": "approve in parallel"}, headers=headers).status_code)

    threads = [threading.Thread(target=go, args=(h,)) for h in (R_MEHTA, ADMIN)]
    [x.start() for x in threads]
    [x.join() for x in threads]
    assert sorted(codes) == [200, 409]
    _fresh(db)
    assert db.scalar(select(func.count()).select_from(HumanReview).where(HumanReview.action == "approve")) == 1


# ============================================================ revocation guard at decision time
def test_memory_revoked_between_lookup_and_decision_blocks_approval(client, db, monkeypatch):
    real = orchestrator.INVOICE_STAGE_FNS["exceptions"]

    def exceptions_then_revocation_lands(ctx, s, inv, ex, st):
        out = real(ctx, s, inv, ex, st)
        s.commit()
        with orchestrator.SessionLocal() as other:  # a revocation committed elsewhere, just before the decision
            other.get(ExceptionMemory, 1).status = "revoked"
            other.commit()
        return out

    monkeypatch.setitem(orchestrator.INVOICE_STAGE_FNS, "exceptions", exceptions_then_revocation_lands)
    inv = _up(client, "EC6a_vindhya_price_10500.pdf")
    assert inv["status"] == "PENDING" and "MEMORY_RESOLUTION_INVALID" in inv["decision_codes"]
    r = client.post(f"/api/reviews/{_task(db, inv['id']).id}/approve", json={"reason": "approve anyway"}, headers=ADMIN)
    assert r.status_code == 409


# ============================================================ re-decision, communications, dashboard
def test_redecide_after_policy_change(client, db):
    _set(db, "approval.auto_approve_limit", "50000")
    inv = _up(client, "H1_sahyadri_SOS-1142.pdf")
    assert inv["status"] == "PENDING"
    _set(db, "approval.auto_approve_limit", "500000")
    r = client.post(f"/api/invoices/{inv['id']}/decision", headers=R_MEHTA).json()
    assert r["status"] == "APPROVED" and _alloc(db, inv["id"]) == "committed"
    assert client.post(f"/api/invoices/{inv['id']}/decision", headers=R_MEHTA).status_code == 409  # final


def test_communication_workflow_requires_human_approval(client, db):
    ec1 = _up(client, "EC1_unreadable_scan.jpg")
    c = client.get(f"/api/communications?invoice_id={ec1['id']}").json()["items"][0]
    assert c["status"] == "draft" and c["recipient"] is None
    assert client.post(f"/api/communications/{c['id']}/approve", headers=R_MEHTA).status_code == 409  # no recipient yet
    edited = client.patch(f"/api/communications/{c['id']}", json={"recipient": "accounts@vendor.example",
                                                                 "body": c["body"] + "\nThank you."}, headers=CLERK).json()
    assert edited["recipient"] == "accounts@vendor.example"
    assert client.post(f"/api/communications/{c['id']}/approve", headers=CLERK).status_code == 403
    ok = client.post(f"/api/communications/{c['id']}/approve", headers=R_MEHTA).json()
    assert ok["status"] == "approved" and ok["approved_by"] == "r.mehta"
    assert client.patch(f"/api/communications/{c['id']}", json={"subject": "x"}, headers=CLERK).status_code == 409


def test_dashboard_reflects_actual_data(client, db):
    for name in ("H1_sahyadri_SOS-1142.pdf", "EC7_sahyadri_wrong_gst.pdf", "X1_ganga_blocked_vendor.pdf", "EC3a_sahyadri_resent_scan.jpg"):
        _up(client, name)
    m = client.get("/api/dashboard/metrics").json()
    assert (m["approved"], m["pending"], m["rejected"]) == (1, 1, 2)
    assert m["duplicates_detected"]["confirmed"] == 1 and m["review_backlog"] == 1
    assert D(m["amount_approved"]) == D("84134") and D(m["amount_awaiting_approval"]) == D("100300")
    assert {f["code"] for f in m["top_findings"]} >= {"TAX_TYPE_MISMATCH", "VENDOR_BLOCKED", "DUPLICATE_CONFIRMED"}
    reviews = client.get("/api/reviews").json()
    assert reviews["total"] == 1 and reviews["items"][0]["invoice"]["status"] == "PENDING"
