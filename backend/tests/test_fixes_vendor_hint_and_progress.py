"""Regression tests for the two pre-Phase-4 fixes.

#3 — low-confidence GSTIN → unverified vendor suggestion for the reviewer, never a verification.
#9 — multi-invoice PDFs: live per-invoice stage progress, and one invoice failing doesn't stop the others.
"""
from __future__ import annotations

import copy

import pytest
from sqlalchemy import select

from app.models import AuditLog, ExtractionResult, Invoice, InvoiceCheck, ProcessingJob
from app.schemas.extraction import FieldValue
from app.services.vendor_service import suggest_vendor
from app.workflow import orchestrator
from tests.conftest import sample

MISREAD = "29AAKCS482IM1ZS"  # Sahyadri's 29AAKCS4821M1ZS with '1' misread as 'I' (fails the check digit)


def _upload(client, name):
    body = client.post("/api/invoices/upload", files={"file": (name, sample(name))}).json()
    return body, client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()


# ============================================================ #3 vendor suggestion (unit)
def test_suggestion_from_ocr_variant_gstin(db):
    hint = suggest_vendor(db, printed_gstin=MISREAD, gstin_confidence=0.45, gstin_evidence=f"GSTIN: {MISREAD}",
                          vendor_name="Sahyadri Office Supplies Pvt Ltd", name_confidence=0.8)
    assert hint["vendor_code"] == "V001" and hint["method"] == "gstin_ocr_variant"
    assert hint["verified"] is False and hint["used_for_verification"] is False
    assert hint["character_differences"] == [{"position": 11, "printed": "I", "registered": "1"}]
    assert hint["extracted"] == {"gstin": MISREAD, "gstin_confidence": 0.45, "gstin_evidence": f"GSTIN: {MISREAD}",
                                 "vendor_name": "Sahyadri Office Supplies Pvt Ltd", "vendor_name_confidence": 0.8}


def test_suggestion_by_name_only_and_none(db):
    by_name = suggest_vendor(db, printed_gstin=None, gstin_confidence=None, gstin_evidence=None,
                             vendor_name="Vindhya Engineering Works", name_confidence=0.9)
    assert by_name["vendor_code"] == "V008" and by_name["method"] == "name_only"
    assert suggest_vendor(db, printed_gstin=None, gstin_confidence=None, gstin_evidence=None,
                          vendor_name="Totally Unknown Traders", name_confidence=0.9) is None


# ============================================================ #3 end to end
@pytest.fixture
def degrade_gstin(monkeypatch):
    """Run the real extraction, then replace only the vendor GSTIN with a low-confidence OCR misread."""
    real = orchestrator.extract_document
    state = {"field": None}

    def wrapped(*args, **kwargs):
        result = real(*args, **kwargs)
        fv = state["field"] or FieldValue(value=MISREAD, raw=MISREAD, status="found", confidence=0.45, page=1,
                                          evidence=f"GSTIN: {MISREAD}", method="rule_parser",
                                          confidence_breakdown={"text": 0.97, "validity": 0.45, "method": 0.95},
                                          notes=["GSTIN fails structural/check-digit validation (possible misread)"])
        result.invoices[0].fields["vendor_gstin"] = fv
        return result

    monkeypatch.setattr(orchestrator, "extract_document", wrapped)
    return state


def test_low_confidence_gstin_gets_unverified_suggestion_and_stays_pending(client, db, degrade_gstin):
    body, snap = _upload(client, "H1_sahyadri_SOS-1142.pdf")
    inv = db.get(Invoice, snap["invoices"][0]["id"])

    # Still the Pending workflow, and nothing was verified
    assert inv.status == "PENDING" and inv.decision_codes == ["LOW_CONFIDENCE"]
    assert inv.vendor_id is None and inv.vendor_gstin_extracted is None and inv.payable_key is None
    stages = {s["key"]: s for s in inv.pipeline}
    assert stages["vendor"]["status"] == "skipped" and "Unverified suggestion" in stages["vendor"]["summary"]
    assert stages["duplicates"]["status"] == "skipped" and stages["po_match"]["status"] == "skipped"

    checks = db.scalars(select(InvoiceCheck).where(InvoiceCheck.invoice_id == inv.id)).all()
    vendor_rows = [c.check_code for c in checks if c.stage == "vendor"]
    assert vendor_rows == ["VENDOR_SUGGESTION"]  # no vendor check passed because of it
    hint = next(c for c in checks if c.check_code == "VENDOR_SUGGESTION")
    assert hint.result == "uncertain" and hint.finding_code is None and hint.severity == "info"
    assert hint.evidence["vendor_code"] == "V001" and hint.evidence["verified"] is False

    # Original OCR confidence and evidence are preserved untouched in the extraction record
    rec = db.scalar(select(ExtractionResult).where(ExtractionResult.invoice_id == inv.id, ExtractionResult.method == "structuring"))
    g = rec.fields["fields"]["vendor_gstin"]
    assert g["value"] == MISREAD and g["confidence"] == 0.45 and g["evidence"] == f"GSTIN: {MISREAD}"

    detail = client.get(f"/api/invoices/{inv.id}").json()
    assert detail["vendor_suggestion"]["vendor_code"] == "V001" and detail["vendor_suggestion"]["used_for_verification"] is False
    assert "unverified" in inv.recommended_action
    assert db.scalar(select(AuditLog).where(AuditLog.invoice_id == inv.id, AuditLog.event_type == "vendor_suggested"))


def test_ungrounded_gstin_is_never_used_for_a_suggestion(client, db, degrade_gstin):
    degrade_gstin["field"] = FieldValue(status="ungrounded", notes=["model value not in document — discarded"])
    _, snap = _upload(client, "H1_sahyadri_SOS-1142.pdf")
    inv = db.get(Invoice, snap["invoices"][0]["id"])
    assert inv.status == "PENDING" and inv.vendor_id is None
    hint = db.scalar(select(InvoiceCheck).where(InvoiceCheck.invoice_id == inv.id, InvoiceCheck.check_code == "VENDOR_SUGGESTION"))
    assert hint.evidence["method"] == "name_only" and hint.evidence["extracted"]["gstin"] is None


# ============================================================ #9 live per-invoice progress
def test_multi_invoice_progress_is_live_per_invoice(client, db, monkeypatch):
    real = orchestrator._sync_job_invoice_stages
    frames: list[dict] = []

    def recording(ctx, running=None):
        real(ctx, running)
        with orchestrator.SessionLocal() as s:
            job = s.get(ProcessingJob, ctx.job_id)
            invs = [s.get(Invoice, i) for i in ctx.invoice_ids]
            frames.append({"job": {x["key"]: (x["status"], x.get("summary")) for x in job.stages},
                           "invoices": [{x["key"]: x["status"] for x in i.pipeline} for i in invs]})

    monkeypatch.setattr(orchestrator, "_sync_job_invoice_stages", recording)
    body, snap = _upload(client, "EC4_indus_inv1+inv2_combined.pdf")
    assert len(snap["invoices"]) == 2 and snap["job"]["status"] == "completed"

    # A frame exists where invoice 1 has finished validating while invoice 2 has not started
    mid = [f for f in frames if f["invoices"][0]["duplicates"] == "passed" and f["invoices"][1]["completeness"] == "pending"]
    assert mid, "no intermediate frame: progress was not published per invoice"
    status, summary = mid[0]["job"]["duplicates"]
    assert status == "running" and "Invoice 1: No duplicate" in summary and "Invoice 2: pending" in summary
    # and frames show each invoice stage going through 'running'
    assert any(f["invoices"][1]["vendor"] == "running" for f in frames)
    # final job view is aggregated per invoice
    final = {s["key"]: s for s in snap["job"]["stages"]}
    assert final["vendor"]["status"] == "passed" and final["vendor"]["summary"].startswith("Invoice 1:")


def test_one_invoice_failing_does_not_stop_the_others(client, db, monkeypatch):
    real_tax = orchestrator.INVOICE_STAGE_FNS["tax"]

    def flaky(ctx, s, inv, ex, st):
        if inv.invoice_number == "IPI/2026/0411":
            raise RuntimeError("simulated tax-service outage")
        return real_tax(ctx, s, inv, ex, st)

    monkeypatch.setitem(orchestrator.INVOICE_STAGE_FNS, "tax", flaky)
    body, snap = _upload(client, "EC4_indus_inv1+inv2_combined.pdf")
    job = snap["job"]
    assert job["status"] == "completed_with_errors" and "invoice 1" in job["error"]

    first, second = (db.get(Invoice, i["id"]) for i in snap["invoices"])
    p1 = {s["key"]: s for s in first.pipeline}
    assert first.status == "PENDING" and first.decision_codes == ["PROCESSING_ERROR"]
    assert p1["vendor"]["status"] == "passed" and p1["tax"]["status"] == "failed" and "simulated" in p1["tax"]["summary"]
    assert p1["arithmetic"]["status"] == "skipped" and p1["duplicates"]["status"] == "skipped"

    p2 = {s["key"]: s["status"] for s in second.pipeline}
    assert second.status == "APPROVED" and p2["tax"] == "passed" and p2["duplicates"] == "passed"

    stages = {s["key"]: s for s in job["stages"]}
    assert stages["tax"]["status"] == "failed"
    assert "Invoice 1: Internal error" in stages["tax"]["summary"] and "Invoice 2: IGST" in stages["tax"]["summary"]
    assert db.scalar(select(AuditLog).where(AuditLog.event_type == "invoice_processing_error", AuditLog.invoice_id == first.id))

    with client.stream("GET", f"/api/jobs/{body['job']['id']}/events") as resp:  # live view terminates
        assert "event: done" in "".join(resp.iter_text())


def test_single_invoice_progress_unchanged(client):
    _, snap = _upload(client, "H1_sahyadri_SOS-1142.pdf")
    st = {s["key"]: s for s in snap["job"]["stages"]}
    assert st["vendor"]["status"] == "passed" and not st["vendor"]["summary"].startswith("Invoice 1:")
    types = [e["type"] for e in snap["events"]]
    assert types.count("stage_started") >= 3 + 5  # 3 document stages + 5 invoice stages


def test_suggestion_wording_is_truthful_when_gstin_was_read_well(client, db):
    """EC-2 stops for a missing invoice number; its GSTIN was read fine — the hint must not claim otherwise."""
    _, snap = _upload(client, "EC2_kaveri_missing_fields.pdf")
    inv = db.get(Invoice, snap["invoices"][0]["id"])
    assert inv.status == "PENDING" and inv.decision_codes == ["MISSING_CRITICAL_FIELDS"] and inv.vendor_id is None
    hint = db.scalar(select(InvoiceCheck).where(InvoiceCheck.invoice_id == inv.id, InvoiceCheck.check_code == "VENDOR_SUGGESTION"))
    assert hint.evidence["vendor_code"] == "V003" and hint.evidence["method"] == "gstin_exact"
    assert "low confidence" not in hint.evidence["basis"] and "did not run" in hint.evidence["basis"]
    assert f"confidence {hint.evidence['extracted']['gstin_confidence']:.2f}" in hint.evidence["basis"]
