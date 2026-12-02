"""Stage 1 ingestion, incl. EC-8 (invalid or unsupported documents)."""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.models import AuditLog, Invoice, InvoiceDocument, ProcessingJob
from app.services.ingestion import validate_file
from tests.conftest import ADMIN, CLERK, VIEWER

MB = 1024 * 1024


def _validate(content: bytes, name: str = "invoice.pdf", max_bytes: int = 15 * MB):
    return validate_file(name, content, max_bytes=max_bytes, max_pages=50)


# ---------- Pure validation ----------
@pytest.mark.parametrize("key,name,kind,text_layer", [
    ("text_pdf", "inv.pdf", "pdf", True),
    ("scanned_pdf", "scan.pdf", "pdf", False),
    ("png", "inv.png", "png", False),
    ("jpeg", "inv.jpg", "jpeg", False),
])
def test_valid_documents_accepted(files, key, name, kind, text_layer):
    r = _validate(files[key], name)
    assert r.accepted, r.reason
    assert r.detected_type == kind
    assert r.has_text_layer is text_layer
    assert r.warnings == []


@pytest.mark.parametrize("key,name,code", [
    ("empty", "inv.pdf", "FILE_EMPTY"),
    ("encrypted_pdf", "inv.pdf", "FILE_ENCRYPTED"),
    ("corrupted_pdf", "inv.pdf", "FILE_CORRUPTED"),
    ("truncated_jpeg", "inv.jpg", "FILE_CORRUPTED"),
    ("blank_pdf", "inv.pdf", "FILE_BLANK"),
    ("blank_png", "inv.png", "FILE_BLANK"),
    ("docx_as_pdf", "invoice.pdf", "FILE_UNSUPPORTED_TYPE"),
    ("exe_as_pdf", "invoice.pdf", "FILE_UNSUPPORTED_TYPE"),
    ("text_file", "invoice.txt", "FILE_UNSUPPORTED_TYPE"),
])
def test_invalid_documents_rejected_with_reason_and_action(files, key, name, code):
    r = _validate(files[key], name)
    assert not r.accepted
    assert r.code == code
    assert r.reason and r.corrective_action


def test_disguised_office_document_is_named_in_reason(files):
    r = _validate(files["docx_as_pdf"], "invoice.pdf")
    assert "Office document" in r.reason


def test_oversized_file_rejected(files):
    r = _validate(files["text_pdf"], max_bytes=100)
    assert r.code == "FILE_TOO_LARGE"


def test_image_pixel_limit_can_be_configured(files):
    r = validate_file("large.png", files["png"], max_bytes=15 * MB, max_pages=50, max_image_pixels=1)
    assert r.code == "IMAGE_TOO_LARGE"


def test_too_many_pages_rejected():
    from tests.conftest import make_text_pdf
    r = validate_file("big.pdf", make_text_pdf(pages=3), max_bytes=15 * MB, max_pages=2)
    assert r.code == "FILE_TOO_MANY_PAGES"


def test_extension_mismatch_processed_by_content_with_warning(files):
    r = _validate(files["png"], "invoice.pdf")
    assert r.accepted and r.detected_type == "png"
    assert any("does not match its content" in w for w in r.warnings)


# ---------- API ----------
def test_upload_accepts_valid_pdf_and_creates_job(client, db, files):
    resp = client.post("/api/invoices/upload", files={"file": ("SOS_1142.pdf", files["text_pdf"], "application/pdf")}, headers=CLERK)
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["accepted"] is True
    assert body["document"]["validation_status"] == "accepted"
    assert body["document"]["uploaded_by"] == "ap.clerk"
    # Tests run the pipeline inline, so the job has already finished by the time the response returns.
    assert body["job"]["status"] == "completed"
    stages = body["job"]["stages"]
    assert stages[0]["key"] == "ingest" and stages[0]["status"] == "passed"

    doc = db.get(InvoiceDocument, body["document"]["id"])
    assert doc.storage_path.startswith("documents/")
    events = [e.event_type for e in db.scalars(select(AuditLog).where(AuditLog.document_id == doc.id))]
    assert events[:2] == ["document_received", "document_accepted"]


def test_rejected_upload_creates_no_invoice_or_decision(client, db, files):
    resp = client.post("/api/invoices/upload", files={"file": ("locked.pdf", files["encrypted_pdf"], "application/pdf")}, headers=CLERK)
    assert resp.status_code == 422
    body = resp.json()
    assert body["document"]["validation_code"] == "FILE_ENCRYPTED"
    assert "password" in body["document"]["corrective_action"].lower()
    assert body["job"]["status"] == "rejected"
    assert all(s["status"] == "skipped" for s in body["job"]["stages"][1:])
    # EC-8: no invoice record, no financial status
    assert db.scalar(select(func.count()).select_from(Invoice)) == 0
    doc = db.get(InvoiceDocument, body["document"]["id"])
    assert doc.storage_path.startswith("quarantine/")
    # ...and quarantined files are never served back
    assert client.get(f"/api/documents/{doc.id}/file").status_code == 404


def test_original_file_served_for_accepted_document(client, files):
    body = client.post("/api/invoices/upload", files={"file": ("x.png", files["png"], "image/png")}).json()
    r = client.get(f"/api/documents/{body['document']['id']}/file")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.content == files["png"]


def test_same_bytes_different_filename_is_linked(client, db, files):
    first = client.post("/api/invoices/upload", files={"file": ("SOS_1142.pdf", files["text_pdf"], "application/pdf")}).json()
    second = client.post("/api/invoices/upload", files={"file": ("scan_copy_final(2).pdf", files["text_pdf"], "application/pdf")}).json()
    assert second["document"]["first_seen_document_id"] == first["document"]["id"]
    assert any("already uploaded" in w for w in second["warnings"])
    assert second["job"]["stages"][0]["status"] == "warning"


def test_path_traversal_filename_is_neutralised(client, db, files):
    body = client.post("/api/invoices/upload", files={"file": ("../../../evil.pdf", files["text_pdf"], "application/pdf")}).json()
    doc = db.get(InvoiceDocument, body["document"]["id"])
    assert doc.safe_filename == "evil.pdf"
    assert ".." not in doc.storage_path


def test_bulk_upload_isolates_bad_files(client, db, files):
    resp = client.post("/api/invoices/bulk-upload", files=[
        ("files", ("a.pdf", files["text_pdf"], "application/pdf")),
        ("files", ("b.pdf", files["corrupted_pdf"], "application/pdf")),
        ("files", ("c.jpg", files["jpeg"], "image/jpeg")),
        ("files", ("d.docx.pdf", files["docx_as_pdf"], "application/pdf")),
    ], headers=CLERK)
    assert resp.status_code == 202
    body = resp.json()
    assert (body["total"], body["accepted"], body["rejected"]) == (4, 2, 2)
    assert [r["accepted"] for r in body["results"]] == [True, False, True, False]
    assert db.scalar(select(func.count()).select_from(ProcessingJob)) == 4


def test_viewer_cannot_upload(client, files):
    r = client.post("/api/invoices/upload", files={"file": ("a.pdf", files["text_pdf"], "application/pdf")}, headers=VIEWER)
    assert r.status_code == 403


def test_invalid_token_rejected(client):
    assert client.get("/api/vendors", headers={"X-User-Token": "nope"}).status_code == 401


def test_job_and_document_endpoints(client, files):
    body = client.post("/api/invoices/upload", files={"file": ("a.pdf", files["text_pdf"], "application/pdf")}, headers=ADMIN).json()
    job = client.get(f"/api/jobs/{body['job']['id']}").json()
    assert job["document_id"] == body["document"]["id"]
    detail = client.get(f"/api/documents/{body['document']['id']}").json()
    assert detail["jobs"][0]["id"] == body["job"]["id"]
    listing = client.get("/api/documents?validation_status=accepted").json()
    assert listing["total"] == 1
    assert client.get("/api/jobs/does-not-exist").status_code == 404


def test_concurrent_validations_run_one_at_a_time(files, monkeypatch):
    """Validation fully decodes the file (≈50 MB for a 12 MP photo). Concurrent uploads must not decode in
    parallel on top of a running OCR job, or a 512 MB instance runs out of memory."""
    import threading
    import time

    from app.services import ingestion

    active = peak = 0
    guard = threading.Lock()
    real = ingestion._validate_image

    def tracked(*args, **kwargs):
        nonlocal active, peak
        with guard:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        try:
            return real(*args, **kwargs)
        finally:
            with guard:
                active -= 1

    monkeypatch.setattr(ingestion, "_validate_image", tracked)
    threads = [threading.Thread(target=_validate, args=(files["png"], "inv.png")) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert peak == 1
