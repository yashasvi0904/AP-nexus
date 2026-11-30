"""Phase 7: endpoints the dashboard uses (run history, samples, personas, rules, reconciliations, dashboard
aggregates, draft provenance, numeric priority) and startup recovery of orphaned invoices."""
from __future__ import annotations

from sqlalchemy import select

from app.core.config import get_settings
from app.models import Invoice, PoAllocation, ProcessingJob, ReviewTask, VendorCommunication
from app.workflow.runner import recover_jobs
from tests.conftest import sample

R_MEHTA = {"X-User-Token": "dev-reviewer-token"}


def _up(client, name):
    body = client.post("/api/invoices/upload", files={"file": (name, sample(name))}).json()
    return client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()


def _fresh(db):
    db.rollback()
    db.expire_all()


def test_run_history_lists_jobs_with_document_and_decisions(client):
    snap = _up(client, "H1_sahyadri_SOS-1142.pdf")
    bad = client.post("/api/invoices/upload", files={"file": ("EC8_corrupted.pdf", sample("EC8_corrupted.pdf"))})
    assert bad.status_code == 422
    runs = client.get("/api/jobs").json()["items"]
    assert len(runs) == 2
    ok = next(r for r in runs if r["id"] == snap["job"]["id"])
    assert ok["status"] == "completed" and ok["document"]["filename"] == "H1_sahyadri_SOS-1142.pdf"
    assert ok["invoices"][0]["status"] == "APPROVED" and ok["duration_ms"] is not None
    rej = next(r for r in runs if r["id"] != snap["job"]["id"])
    assert rej["status"] == "rejected" and rej["document"]["validation_code"] == "FILE_CORRUPTED" and rej["invoices"] == []


def test_demo_samples_listed_and_submitted_through_real_ingestion(client):
    items = client.get("/api/demo/samples").json()["items"]
    assert any(s["file"] == "H1_sahyadri_SOS-1142.pdf" and s["expected_status"] == "APPROVED" for s in items)
    r = client.post("/api/demo/samples/H1_sahyadri_SOS-1142.pdf").json()
    assert r["accepted"] is True
    snap = client.get(f"/api/jobs/{r['job_id']}/snapshot").json()
    assert snap["invoices"][0]["status"] == "APPROVED"
    assert client.post("/api/demo/samples/not_in_manifest.pdf").status_code == 404  # only manifest files
    assert client.post("/api/demo/samples/..%2F..%2Fbackend%2F.env").status_code in (404, 405)  # traversal never served
    assert client.post("/api/demo/samples/H1_sahyadri_SOS-1142.pdf", headers={"X-User-Token": "dev-auditor-token"}).status_code == 403


def test_demo_samples_and_personas_refused_when_not_dev(client, monkeypatch):
    s = get_settings()
    assert client.get("/api/dev/personas").json()["items"][0]["username"] == "admin"
    monkeypatch.setattr(s, "require_auth", True)
    assert client.get("/api/dev/personas").status_code == 404
    monkeypatch.setattr(s, "require_auth", False)
    monkeypatch.setattr(s, "environment", "prod")
    assert client.get("/api/dev/personas").status_code == 404
    assert client.get("/api/demo/samples").status_code == 403


def test_rules_catalogue_exposed_read_only(client):
    rules = client.get("/api/rules").json()["rules"]
    assert rules["DUPLICATE_CONFIRMED"]["category"] == "reject"
    assert rules["PRICE_VARIANCE"]["category"] == "overridable" and rules["PRICE_VARIANCE"]["vendor_actionable"]
    assert rules["PIPELINE_INCOMPLETE"]["category"] == "blocking"


def test_reconciliation_centre_reads_stored_results(client):
    _up(client, "H1_sahyadri_SOS-1142.pdf")
    _up(client, "X2_deccan_partial_delivery.pdf")
    rows = {r["invoice_number"]: r for r in client.get("/api/reconciliations").json()["items"]}
    h1 = rows["SOS/26-27/1142"]
    assert h1["match_status"] == "matched" and h1["open_findings"] == [] and h1["allocation"] == "committed"
    assert h1["lines_matched"] == h1["lines"] == 3
    x2 = next(r for r in rows.values() if r["vendor"].startswith("Deccan"))
    assert "QTY_OVER_RECEIVED" in x2["open_findings"] and x2["status"] == "PENDING"


def test_po_position_reports_excess_and_reservation_from_the_backend(client):
    """EC-4: invoices 1+2 use ₹75,000 of PO-2026-0501 (₹1,00,000); invoice 3 adds ₹40,000 → over by ₹15,000,
    nothing reserved, balance unchanged. EC-5's verified bundle line counts as matched."""
    _up(client, "EC4_indus_inv1+inv2_combined.pdf")
    inv3 = _up(client, "EC4_indus_inv3_IPI-0502.pdf")["invoices"][0]
    _up(client, "EC5_deccan_bundled_package.pdf")
    rows = {r["invoice_id"]: r for r in client.get("/api/reconciliations").json()["items"]}
    r3 = rows[inv3["id"]]
    assert r3["excess_over_po"] == "15000.00" and r3["balance_reserved"] is False and r3["remaining_after"] == "25000.00"
    detail = client.get(f"/api/invoices/{inv3['id']}/reconciliation").json()["reconciliation"]
    assert detail["excess_over_po"] == "15000.00" and detail["balance_reserved"] is False
    ok = [r for r in rows.values() if r["invoice_number"] in ("IPI/2026/0411", "IPI/2026/0457")]
    assert all(r["excess_over_po"] == "0.00" and r["balance_reserved"] for r in ok)
    bundle = next(r for r in rows.values() if r["match_type"] and "bundle" in str(r["match_type"]) or r["vendor"].startswith("Deccan"))
    assert bundle["lines_matched"] == bundle["lines"]


def test_dashboard_aggregates_come_from_stored_data(client):
    _up(client, "H1_sahyadri_SOS-1142.pdf")
    _up(client, "X1_ganga_blocked_vendor.pdf")
    m = client.get("/api/dashboard/metrics").json()
    assert m["value_by_status"]["APPROVED"] == "84134.00"
    assert m["payment_holds"] == 0 and m["processing_errors"] == 0
    stages = {s["key"]: s for s in m["stage_outcomes"]}
    assert stages["vendor"]["passed"] == 1 and stages["vendor"]["failed"] == 1
    assert [s["key"] for s in m["stage_outcomes"]][:2] == ["completeness", "vendor"]  # pipeline order
    ganga = next(v for v in m["vendor_exceptions"] if v["vendor"].startswith("Ganga"))
    assert ganga["with_exceptions"] == 1 and ganga["rejected"] == 1


def test_payment_hold_counted_on_dashboard_after_revocation(client):
    _up(client, "EC6a_vindhya_price_10500.pdf")
    client.post("/api/exceptions/1/revoke", json={"reason": "contract amendment found unsigned"}, headers=R_MEHTA)
    assert client.get("/api/dashboard/metrics").json()["payment_holds"] == 1


def test_review_tasks_carry_numeric_priority_and_drafts_carry_provenance(client, db):
    snap = _up(client, "EC7_sahyadri_wrong_gst.pdf")
    inv_id = snap["invoices"][0]["id"]
    task = client.get("/api/reviews").json()["items"][0]
    assert task["priority"] == "high" and task["priority_rank"] == 1
    d = client.get(f"/api/communications?invoice_id={inv_id}").json()["items"][0]
    assert d["kind"] == "request" and d["edited_by"] is None and d["outdated"] is False and d["codes"] == ["TAX_TYPE_MISMATCH"]
    client.patch(f"/api/communications/{d['id']}", json={"body": "Edited wording"}, headers=R_MEHTA)
    d = client.get(f"/api/communications?invoice_id={inv_id}").json()["items"][0]
    assert d["edited_by"] == "r.mehta" and d["body"] == "Edited wording"


def test_stale_flag_when_findings_change_after_a_human_edit(client, db):
    """EC-2 draft edited by a reviewer; correcting the fields removes the vendor ask → the edited draft is
    kept (never regenerated) and flagged outdated for the reviewer."""
    from app.services import config_service

    config_service.set_value(db, "approval.auto_approve_limit", "1000", changed_by="admin", reason="keep pending")
    db.commit()
    snap = _up(client, "EC2_kaveri_missing_fields.pdf")
    inv_id = snap["invoices"][0]["id"]
    d = client.get(f"/api/communications?invoice_id={inv_id}").json()["items"][0]
    client.patch(f"/api/communications/{d['id']}", json={"body": "Hand-written request"}, headers=R_MEHTA)
    task = next(t for t in client.get("/api/reviews").json()["items"] if t["invoice"]["id"] == inv_id)
    r = client.post(f"/api/reviews/{task['id']}/correct-fields", headers=R_MEHTA, json={
        "corrections": {"invoice_number": "KL/26-27/0388", "po_number": "PO-2026-0701"}, "reason": "confirmed by phone"}).json()
    assert r["status"] == "PENDING" and r["decision_codes"] == ["ABOVE_AUTO_APPROVAL_LIMIT"]
    d = client.get(f"/api/communications?invoice_id={inv_id}").json()["items"][0]
    assert d["status"] == "draft" and d["body"] == "Hand-written request"  # preserved
    assert d["outdated"] is True and "r.mehta" in d["outdated_reason"] and d["current_codes"] == ["ABOVE_AUTO_APPROVAL_LIMIT"]


def test_recovery_finalises_invoice_orphaned_by_a_crash(client, db):
    """A server killed mid-run leaves the job 'running' and the invoice 'PROCESSING' (holding a PO
    reservation). Startup recovery must not leave it invisible or holding balance."""
    snap = _up(client, "H1_sahyadri_SOS-1142.pdf")
    inv_id, job_id = snap["invoices"][0]["id"], snap["job"]["id"]
    _fresh(db)
    inv = db.get(Invoice, inv_id)
    inv.status = "PROCESSING"  # simulate: the process died during GRN matching
    inv.pipeline = [dict(s, status="running") if s["key"] == "grn_match" else
                    dict(s, status="pending") if s["key"] in ("exceptions", "decision") else s for s in inv.pipeline]
    db.get(ProcessingJob, job_id).status = "running"
    alloc = db.scalar(select(PoAllocation).where(PoAllocation.invoice_id == inv_id))
    alloc.status = "reserved"
    db.commit()

    out = recover_jobs()
    assert out["interrupted"] == 1 and out["orphaned_invoices"] == 1
    _fresh(db)
    inv = db.get(Invoice, inv_id)
    assert inv.status == "PENDING" and inv.decision_codes == ["PROCESSING_ERROR"]
    st = {s["key"]: s for s in inv.pipeline}
    assert st["grn_match"]["status"] == "failed" and st["grn_match"]["summary"].startswith("Internal error")
    assert st["exceptions"]["status"] == "skipped"
    assert db.scalar(select(PoAllocation.status).where(PoAllocation.invoice_id == inv_id)) == "released"
    task = db.scalar(select(ReviewTask).where(ReviewTask.invoice_id == inv_id, ReviewTask.status == "open"))
    assert task is not None and task.task_type == "PROCESSING_ERROR"
    assert db.get(ProcessingJob, job_id).status == "failed"
    # a re-decision still cannot approve it
    r = client.post(f"/api/invoices/{inv_id}/decision", headers=R_MEHTA).json()
    assert r["status"] == "PENDING" and "PROCESSING_ERROR" in r["codes"]
    assert db.scalar(select(VendorCommunication).where(VendorCommunication.invoice_id == inv_id)) is None  # nothing to ask the vendor
