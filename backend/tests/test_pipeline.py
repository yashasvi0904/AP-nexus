"""End-to-end through the API: upload → job → stages → invoice records (EC-1, EC-2, EC-8, multi-invoice)."""
from __future__ import annotations

from sqlalchemy import func, select

from app.models import ExtractionResult, Invoice, ProcessingJob
from app.workflow.orchestrator import run_job
from tests.conftest import ADMIN, sample


def _upload(client, name, headers=ADMIN):
    r = client.post("/api/invoices/upload", files={"file": (name, sample(name))}, headers=headers)
    return r, r.json()


def _stages(snap):
    return {s["key"]: s["status"] for s in snap["job"]["stages"]}


def test_happy_path_extracts_and_passes_gate(client, db):
    r, body = _upload(client, "H1_sahyadri_SOS-1142.pdf")
    assert r.status_code == 202
    snap = client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()
    assert snap["job"]["status"] == "completed"
    st = _stages(snap)
    assert st["quality"] == "passed" and st["text_extraction"] == "passed" and st["structuring"] == "passed"
    assert st["completeness"] == "passed"
    assert st["vendor"] == "passed" and st["duplicates"] == "passed"
    assert st["po_match"] == "passed" and st["grn_match"] == "passed"
    assert st["exceptions"] == "passed"
    assert st["decision"] == "passed" and snap["invoices"][0]["status"] == "APPROVED"
    inv = snap["invoices"][0]
    assert inv["invoice_number"] == "SOS/26-27/1142" and inv["grand_total"] == "84134.00"
    detail = client.get(f"/api/invoices/{inv['id']}").json()
    f = detail["extraction"]["fields"]
    assert f["invoice_number"]["evidence"] and f["invoice_number"]["confidence"] >= 0.85
    assert len(detail["line_items"]) == 3
    events = [e["type"] for e in snap["events"]]
    assert events[0] == "document_received" and "invoice_extracted" in events and events[-1] == "job_completed"


def test_ec1_unreadable_goes_pending_without_any_extracted_data(client, db):
    _, body = _upload(client, "EC1_unreadable_scan.jpg")
    snap = client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()
    st = _stages(snap)
    assert st["text_extraction"] == "failed" and st["structuring"] == "skipped" and st["po_match"] == "skipped"
    inv = db.get(Invoice, snap["invoices"][0]["id"])
    assert inv.status == "PENDING" and inv.decision_codes == ["UNREADABLE_DOCUMENT"]
    assert inv.invoice_number is None and inv.grand_total is None and inv.vendor_name_extracted is None
    assert "legible copy" in inv.recommended_action
    attempts = db.scalars(select(ExtractionResult).where(ExtractionResult.job_id == body["job"]["id"])).all()
    assert len(attempts) >= 3  # every recovery attempt recorded


def test_ec2_missing_fields_pending_with_specific_request(client, db):
    _, body = _upload(client, "EC2_kaveri_missing_fields.pdf")
    snap = client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()
    inv = db.get(Invoice, snap["invoices"][0]["id"])
    assert inv.status == "PENDING" and inv.decision_codes == ["MISSING_CRITICAL_FIELDS"]
    assert "Invoice number" in inv.recommended_action
    assert _stages(snap)["po_match"] == "skipped"


def test_unrelated_image_rejected_as_document_with_no_invoice(client, db):
    _, body = _upload(client, "EC8_IMG_2041_wrong_attachment.jpg")
    snap = client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()
    assert snap["job"]["status"] == "rejected" and snap["invoices"] == []
    doc = client.get(f"/api/documents/{body['document']['id']}").json()["document"]
    assert doc["validation_status"] == "rejected" and doc["validation_code"] == "NOT_AN_INVOICE"
    assert db.scalar(select(func.count()).select_from(Invoice)) == 0


def test_multi_invoice_pdf_creates_two_records(client):
    _, body = _upload(client, "EC4_indus_inv1+inv2_combined.pdf")
    snap = client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()
    assert [i["invoice_number"] for i in snap["invoices"]] == ["IPI/2026/0411", "IPI/2026/0457"]
    assert "Invoice 1:" in next(s for s in snap["job"]["stages"] if s["key"] == "completeness")["summary"]


def test_job_cannot_run_twice(client, db):
    _, body = _upload(client, "H1_sahyadri_SOS-1142.pdf")
    run_job(body["job"]["id"])  # already completed → not claimable
    assert db.scalar(select(func.count()).select_from(Invoice)) == 1


def test_reprocess_supersedes_previous_records(client, db):
    _, body = _upload(client, "EC2_kaveri_missing_fields.pdf")
    first_id = client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()["invoices"][0]["id"]
    r = client.post(f"/api/invoices/{first_id}/retry-extraction", json={"reason": "vendor confirmed layout"})
    assert r.status_code == 202
    db.expire_all()
    assert db.get(Invoice, first_id).status == "SUPERSEDED"
    new = client.get(f"/api/jobs/{r.json()['job_id']}/snapshot").json()["invoices"][0]
    assert new["id"] != first_id and new["status"] == "PENDING"
    assert db.scalar(select(func.count()).select_from(ProcessingJob)) == 2


def test_invoice_queue_and_text_endpoints(client):
    _, body = _upload(client, "H1_sahyadri_SOS-1142.pdf")
    inv_id = client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()["invoices"][0]["id"]
    q = client.get("/api/invoices?q=SOS").json()
    assert q["total"] == 1
    t = client.get(f"/api/invoices/{inv_id}/extraction-text").json()
    assert t["method"] == "pdf_text" and "SOS/26-27/1142" in t["text"]
    assert client.get("/api/llm/status").json()["enabled"] is False


def test_sse_stream_emits_snapshot_and_done(client):
    _, body = _upload(client, "H1_sahyadri_SOS-1142.pdf")
    with client.stream("GET", f"/api/jobs/{body['job']['id']}/events") as resp:
        text = "".join(resp.iter_text())
    assert "event: snapshot" in text and "event: done" in text
