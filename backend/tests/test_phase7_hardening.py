"""Phase 7 review: payment holds can be released (with authority), stale drafts must be re-reviewed before
approval, and an unreadable document's run shows the decision that was actually made."""
from __future__ import annotations

from decimal import Decimal as D

from sqlalchemy import select

from app.models import AuditLog, HumanReview, ReviewTask, User
from app.services import config_service
from tests.conftest import sample

R_MEHTA = {"X-User-Token": "dev-reviewer-token"}
A_IYER = {"X-User-Token": "dev-reviewer2-token"}
AUDITOR = {"X-User-Token": "dev-auditor-token"}


def _up(client, name):
    body = client.post("/api/invoices/upload", files={"file": (name, sample(name))}).json()
    return client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()


def _hold_task(client, invoice_id):
    return next(t for t in client.get("/api/reviews?status=active").json()["items"]
                if t["invoice"]["id"] == invoice_id and t["task_type"] == "MEMORY_REVOKED_AFTER_FINAL")


# ---------------------------------------------------------------- payment holds
def test_payment_hold_released_by_authorised_reviewer_with_reason(client, db):
    inv = _up(client, "EC6a_vindhya_price_10500.pdf")["invoices"][0]
    assert inv["status"] == "APPROVED"
    client.post("/api/exceptions/1/revoke", json={"reason": "amendment unsigned"}, headers=R_MEHTA)
    task = _hold_task(client, inv["id"])
    assert client.get("/api/payments/queue").json()["on_hold"] == 1

    url = f"/api/reviews/{task['id']}/release-hold"
    assert client.post(url, json={"reason": "x"}, headers=R_MEHTA).status_code == 422          # reason required
    assert client.post(url, json={"reason": "signed copy received"}, headers=AUDITOR).status_code == 403  # role

    # authority: a reviewer whose limit is below the invoice total may not release it (audited)
    iyer = db.scalar(select(User).where(User.username == "a.iyer"))
    iyer.approval_limit = D("50000")
    db.commit()
    r = client.post(url, json={"reason": "signed copy received from vendor"}, headers=A_IYER)
    assert r.status_code == 403
    db.rollback(); db.expire_all()
    assert db.scalar(select(AuditLog).where(AuditLog.event_type == "review_denied", AuditLog.invoice_id == inv["id"])) is not None

    r = client.post(url, json={"reason": "Signed amendment CA-2026-014 received; price confirmed"}, headers=R_MEHTA)
    assert r.status_code == 200 and r.json()["hold"] is False
    q = client.get("/api/payments/queue").json()
    assert q["on_hold"] == 0 and next(i for i in q["items"] if i["id"] == inv["id"])["hold"] is False
    assert client.get("/api/dashboard/metrics").json()["payment_holds"] == 0
    db.rollback(); db.expire_all()
    t = db.get(ReviewTask, task["id"])
    assert t.status == "resolved"
    hr = db.scalar(select(HumanReview).where(HumanReview.invoice_id == inv["id"], HumanReview.action == "release_hold"))
    assert hr is not None and "Signed amendment" in hr.reason and hr.final_status == "APPROVED"
    assert db.scalar(select(AuditLog).where(AuditLog.event_type == "payment_hold_released")) is not None
    assert client.post(url, json={"reason": "again please"}, headers=R_MEHTA).status_code == 409  # already released


def test_release_hold_only_for_hold_tasks(client):
    inv = _up(client, "EC7_sahyadri_wrong_gst.pdf")["invoices"][0]
    task = next(t for t in client.get("/api/reviews").json()["items"] if t["invoice"]["id"] == inv["id"])
    r = client.post(f"/api/reviews/{task['id']}/release-hold", json={"reason": "not a hold task"}, headers=R_MEHTA)
    assert r.status_code == 409


# ---------------------------------------------------------------- stale drafts
def _stale_ec2(client, db):
    config_service.set_value(db, "approval.auto_approve_limit", "1000", changed_by="admin", reason="keep pending")
    db.commit()
    inv = _up(client, "EC2_kaveri_missing_fields.pdf")["invoices"][0]
    d = client.get(f"/api/communications?invoice_id={inv['id']}").json()["items"][0]
    client.patch(f"/api/communications/{d['id']}", json={"body": "Hand-written request", "recipient": "ap@kaveri.example"}, headers=R_MEHTA)
    task = next(t for t in client.get("/api/reviews").json()["items"] if t["invoice"]["id"] == inv["id"])
    client.post(f"/api/reviews/{task['id']}/correct-fields", headers=R_MEHTA, json={
        "corrections": {"invoice_number": "KL/26-27/0388", "po_number": "PO-2026-0701"}, "reason": "confirmed by phone"})
    d = client.get(f"/api/communications?invoice_id={inv['id']}").json()["items"][0]
    assert d["outdated"] is True
    return d


def test_stale_draft_cannot_be_approved_until_re_reviewed(client, db):
    d = _stale_ec2(client, db)
    r = client.post(f"/api/communications/{d['id']}/approve", headers=R_MEHTA)
    assert r.status_code == 409 and "stale" in r.json()["detail"].lower()


def test_re_editing_a_stale_draft_clears_the_flag(client, db):
    d = _stale_ec2(client, db)
    client.patch(f"/api/communications/{d['id']}", json={"body": "Updated after the correction: please confirm the PO."}, headers=R_MEHTA)
    d2 = client.get(f"/api/communications?invoice_id={d['invoice_id']}").json()["items"][0]
    assert d2["outdated"] is False and d2["outdated_reason"] is None and d2["edited_by"] == "r.mehta"
    assert client.post(f"/api/communications/{d['id']}/approve", headers=R_MEHTA).status_code == 200


def test_recipient_only_edit_does_not_clear_stale_flag(client, db):
    d = _stale_ec2(client, db)
    client.patch(f"/api/communications/{d['id']}", json={"recipient": "accounts@kaveri.example"}, headers=R_MEHTA)
    assert client.get(f"/api/communications?invoice_id={d['invoice_id']}").json()["items"][0]["outdated"] is True


# ---------------------------------------------------------------- upload warnings are persisted
def test_identical_file_warning_is_stored_on_the_document(client):
    first = client.post("/api/invoices/upload", files={"file": ("H1_sahyadri_SOS-1142.pdf", sample("H1_sahyadri_SOS-1142.pdf"))}).json()
    second = client.post("/api/invoices/upload", files={"file": ("copy.pdf", sample("H1_sahyadri_SOS-1142.pdf"))}).json()
    assert any("Identical file content" in w for w in second["warnings"])           # in the upload response
    doc = client.get(f"/api/documents/{second['document']['id']}").json()["document"]
    assert doc["first_seen_document_id"] == first["document"]["id"]
    assert any("Identical file content" in w for w in doc["validation_details"]["warnings"])  # and persisted


# ---------------------------------------------------------------- bulk upload with real background workers
def test_bulk_upload_with_background_workers_does_not_lock_the_database(client, monkeypatch):
    """Tests normally process inline. Here jobs run on the worker pool exactly as in production, so a worker
    commits while the request is still ingesting the next file (this returned HTTP 500 'database is locked')."""
    import time

    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "process_inline", False)
    names = ["EC1_unreadable_scan.jpg", "EC8_IMG_2041_wrong_attachment.jpg", "EC3a_sahyadri_resent_scan.jpg", "H1_sahyadri_SOS-1142.pdf"]
    r = client.post("/api/invoices/bulk-upload", files=[("files", (n, sample(n))) for n in names])
    assert r.status_code == 202, r.text[:300]
    body = r.json()
    assert body["total"] == 4 and body["accepted"] == 4
    deadline = time.time() + 120  # let the workers finish before the test database is torn down
    while time.time() < deadline:
        jobs = client.get("/api/jobs").json()["items"]
        if all(j["status"] in ("completed", "completed_with_errors", "failed", "rejected") for j in jobs):
            break
        time.sleep(0.5)
    statuses = {j["document"]["filename"]: j["status"] for j in client.get("/api/jobs").json()["items"]}
    assert statuses["H1_sahyadri_SOS-1142.pdf"] == "completed" and statuses["EC1_unreadable_scan.jpg"] == "completed"
    assert all(s != "failed" for s in statuses.values()), statuses


# ---------------------------------------------------------------- unreadable run view
def test_unreadable_document_run_shows_the_decision_stage(client):
    snap = _up(client, "EC1_unreadable_scan.jpg")
    stages = {s["key"]: s for s in snap["job"]["stages"]}
    assert snap["invoices"][0]["status"] == "PENDING"
    assert stages["decision"]["status"] == "warning", stages["decision"]
    assert "UNREADABLE_DOCUMENT" in (stages["decision"]["summary"] or "")
