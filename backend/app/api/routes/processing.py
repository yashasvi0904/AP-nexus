"""Invoice detail, live job events (SSE), re-processing and LLM status."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import get_current_user, require_roles
from app.db.session import ReadSession, get_db
from app.llm.router import get_router
from app.models import (AuditLog, DuplicateMatch, ExtractionResult, Invoice, InvoiceCheck, InvoiceDocument, PoAllocation, ProcessingJob,
                        User)
from app.schemas.api import DocumentOut, JobOut
from app.workflow.runner import ReprocessError, reprocess_document

router = APIRouter()
TERMINAL = {"completed", "completed_with_errors", "failed", "rejected"}


def _dec(v):
    return str(v) if v is not None else None


@router.get("/invoices/{invoice_id}", tags=["invoices"])
def invoice_detail(invoice_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict[str, Any]:
    inv = db.get(Invoice, invoice_id)
    if inv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
    doc = db.get(InvoiceDocument, inv.document_id)
    structuring = db.scalar(select(ExtractionResult).where(ExtractionResult.invoice_id == inv.id, ExtractionResult.method == "structuring")
                            .order_by(ExtractionResult.id.desc()))
    attempts = db.scalars(select(ExtractionResult).where(ExtractionResult.job_id == inv.job_id, ExtractionResult.invoice_id.is_(None))
                          .order_by(ExtractionResult.attempt_no)).all()
    return {
        "invoice": {
            "id": inv.id, "public_id": inv.public_id, "status": inv.status, "status_reason": inv.status_reason,
            "decision_codes": inv.decision_codes, "recommended_action": inv.recommended_action, "decided_at": inv.decided_at,
            "decided_by": inv.decided_by, "vendor_id": inv.vendor_id, "vendor_name": inv.vendor_name_extracted,
            "vendor_gstin": inv.vendor_gstin_extracted, "invoice_number": inv.invoice_number, "invoice_date": inv.invoice_date,
            "due_date": inv.due_date, "po_number": inv.po_number, "currency": inv.currency, "place_of_supply": inv.place_of_supply,
            "subtotal": _dec(inv.subtotal), "taxable_value": _dec(inv.taxable_value), "cgst": _dec(inv.cgst), "sgst": _dec(inv.sgst),
            "igst": _dec(inv.igst), "round_off": _dec(inv.round_off), "grand_total": _dec(inv.grand_total),
            "extraction_confidence": inv.extraction_confidence, "extraction_method": inv.extraction_method,
            "document_type": inv.document_type, "pages": [inv.page_start, inv.page_end], "pipeline": inv.pipeline,
            "processing_ms": inv.processing_ms, "job_id": inv.job_id, "created_at": inv.created_at,
        },
        "line_items": [{"line_no": i.line_no, "description": i.description, "hsn_sac": i.hsn_sac, "quantity": _dec(i.quantity),
                        "uom": i.uom, "unit_price": _dec(i.unit_price), "line_total": _dec(i.line_total)} for i in inv.items],
        "extraction": structuring.fields if structuring else None,
        "llm": {"provider": structuring.llm_provider, "model": structuring.llm_model, "tokens_in": structuring.tokens_in,
                "tokens_out": structuring.tokens_out, "cached": structuring.cached} if structuring else None,
        "text_attempts": [{"attempt_no": a.attempt_no, "method": a.method, "engine": a.engine, "preprocessing": a.preprocessing,
                           "readability": a.text_quality, "confidence": a.mean_confidence, "duration_ms": a.duration_ms,
                           "success": a.success, "error": a.error} for a in attempts],
        "document": DocumentOut.model_validate(doc).model_dump(mode="json") | {"quality_report": doc.quality_report},
        "checks": _checks(db, inv.id),
        "duplicates": [{"matched_invoice_id": m.matched_invoice_id,
                        "matched_public_id": db.get(Invoice, m.matched_invoice_id).public_id,
                        "classification": m.classification, "score": m.score, "signals": m.signals}
                       for m in db.scalars(select(DuplicateMatch).where(DuplicateMatch.invoice_id == inv.id))],
        "duplicate_of_id": inv.duplicate_of_id,
        # Unverified vendor hint for invoices that stopped before verification (never used to verify/approve)
        "vendor_suggestion": next((c["evidence"] for c in _checks(db, inv.id) if c["check"] == "VENDOR_SUGGESTION"), None),
    }


def _checks(db: Session, invoice_id: int, all_runs: bool = False) -> list[dict[str, Any]]:
    from app.services.decision_engine import latest_run

    q = select(InvoiceCheck).where(InvoiceCheck.invoice_id == invoice_id)
    if not all_runs:
        q = q.where(InvoiceCheck.run_no == latest_run(db, invoice_id))
    rows = db.scalars(q.order_by(InvoiceCheck.id)).all()
    return [{"id": c.id, "run_no": c.run_no, "stage": c.stage, "check": c.check_code, "finding": c.finding_code, "result": c.result,
             "severity": c.severity, "message": c.message, "expected": c.expected, "actual": c.actual, "evidence": c.evidence,
             "resolved_by": c.resolved_by} for c in rows]


@router.get("/invoices/{invoice_id}/checks", tags=["invoices"])
def invoice_checks(invoice_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict[str, Any]:
    if db.get(Invoice, invoice_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
    checks = _checks(db, invoice_id)
    return {"total": len(checks), "failed": sum(c["result"] == "fail" for c in checks),
            "needs_attention": sum(c["result"] in ("warn", "uncertain") for c in checks), "checks": checks}


@router.get("/invoices/{invoice_id}/document", tags=["invoices"])
def invoice_document(invoice_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    inv = db.get(Invoice, invoice_id)
    if inv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
    return RedirectResponse(f"/api/documents/{inv.document_id}/file")


@router.get("/invoices/{invoice_id}/extraction-text", tags=["invoices"])
def invoice_text(invoice_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict[str, Any]:
    """The text the extraction actually saw (best attempt) — so reviewers can check evidence."""
    inv = db.get(Invoice, invoice_id)
    if inv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
    rows = db.scalars(select(ExtractionResult).where(ExtractionResult.job_id == inv.job_id, ExtractionResult.invoice_id.is_(None),
                                                     ExtractionResult.success.is_(True))).all()
    best = max(rows, key=lambda r: r.text_quality or 0, default=None)
    return {"method": best.method if best else None, "readability": best.text_quality if best else None,
            "text": best.raw_text if best else None}


class ReprocessBody(BaseModel):
    reason: str = Field("Manual re-process", max_length=300)


@router.post("/invoices/{invoice_id}/retry-extraction", tags=["invoices"], status_code=202)
def retry_extraction(invoice_id: int, body: ReprocessBody | None = None, db: Session = Depends(get_db),
                     user: User = Depends(require_roles("admin", "reviewer", "ap_clerk"))) -> dict[str, Any]:
    inv = db.get(Invoice, invoice_id)
    if inv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
    try:
        job_id = reprocess_document(inv.document_id, user.username, (body.reason if body else "Retry extraction"))
    except ReprocessError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return {"job_id": job_id, "document_id": inv.document_id}


@router.post("/documents/{document_id}/reprocess", tags=["documents"], status_code=202)
def reprocess(document_id: int, body: ReprocessBody | None = None,
              user: User = Depends(require_roles("admin", "reviewer", "ap_clerk"))) -> dict[str, Any]:
    try:
        job_id = reprocess_document(document_id, user.username, (body.reason if body else "Manual re-process"))
    except ReprocessError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return {"job_id": job_id, "document_id": document_id}


def _job_snapshot(job_id: str) -> dict[str, Any] | None:
    with ReadSession() as db:
        job = db.get(ProcessingJob, job_id)
        if job is None:
            return None
        invoices = db.scalars(select(Invoice).where(Invoice.job_id == job_id).order_by(Invoice.id)).all()
        events = db.scalars(select(AuditLog).where(AuditLog.job_id == job_id).order_by(AuditLog.id)).all()
        return {
            "job": JobOut.model_validate(job).model_dump(mode="json"),
            "invoices": [{"id": i.id, "public_id": i.public_id, "status": i.status, "decision_codes": i.decision_codes,
                          "invoice_number": i.invoice_number, "vendor_name": i.vendor_name_extracted,
                          "grand_total": _dec(i.grand_total), "pipeline": i.pipeline} for i in invoices],
            "events": [{"id": e.id, "at": e.created_at.isoformat(), "type": e.event_type, "stage": e.stage, "message": e.message}
                       for e in events],
        }


@router.get("/jobs/{job_id}/events", tags=["jobs"])
async def job_events(job_id: str, request: Request, _: User = Depends(get_current_user)):
    """Server-Sent Events: emits a full snapshot whenever the job changes; closes when it finishes."""
    if _job_snapshot(job_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")

    async def stream():
        last = None
        quiet = 0
        for _ in range(1200):  # hard stop after ~10 minutes
            if await request.is_disconnected():
                return
            snap = await asyncio.to_thread(_job_snapshot, job_id)
            payload = json.dumps(snap, default=str)
            if payload != last:
                last, quiet = payload, 0
                yield f"event: snapshot\ndata: {payload}\n\n"
            else:
                quiet += 1
                if quiet % 10 == 0:  # heartbeat every ~5 s so clients can tell "no news" from a dead connection
                    yield ": keepalive\n\n"
            if snap and snap["job"]["status"] in TERMINAL:
                yield "event: done\ndata: {}\n\n"
                return
            await asyncio.sleep(0.5)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/jobs/{job_id}/snapshot", tags=["jobs"])
def job_snapshot(job_id: str, _: User = Depends(get_current_user)) -> dict[str, Any]:
    snap = _job_snapshot(job_id)
    if snap is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    return snap


@router.get("/llm/status", tags=["system"])
def llm_status(_: User = Depends(get_current_user)) -> dict[str, Any]:
    settings = get_settings()
    r = get_router(settings)
    return {"primary": settings.llm_provider, "fallbacks": settings.llm_fallbacks, "enabled": r.enabled,
            "providers": r.status(), "cache_enabled": settings.llm_cache_enabled}


@router.get("/invoices/{invoice_id}/reconciliation", tags=["invoices"])
def invoice_reconciliation(invoice_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict[str, Any]:
    """Three-way match view: invoice lines ↔ PO lines ↔ GRN quantities, plus cumulative PO utilisation."""
    from app.models import GoodsReceipt, PurchaseOrder, ReconciliationResult

    inv = db.get(Invoice, invoice_id)
    if inv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
    rec = db.scalar(select(ReconciliationResult).where(ReconciliationResult.invoice_id == invoice_id)
                    .order_by(ReconciliationResult.id.desc()))
    if rec is None:
        return {"invoice_id": invoice_id, "reconciliation": None, "reason": "PO matching has not run for this invoice"}
    po = db.get(PurchaseOrder, rec.po_id) if rec.po_id else None
    alloc = db.scalar(select(PoAllocation).where(PoAllocation.invoice_id == invoice_id))
    out: dict[str, Any] = {
        "invoice_id": invoice_id,
        "reconciliation": {"status": rec.status, "po_identification": rec.po_identification, "match_type": rec.match_type,
                           "po_value": _dec(rec.po_value), "previously_allocated": _dec(rec.previously_allocated),
                           "this_invoice_at_po_price": _dec(rec.this_invoice_amount), "remaining_after": _dec(rec.remaining_after),
                           **po_position(rec, alloc),
                           "mapping_confidence": rec.mapping_confidence, "summary": rec.summary, "lines": rec.line_comparisons},
        "po": None,
    }
    if po is not None:
        allocations = db.execute(select(PoAllocation, Invoice.public_id, Invoice.invoice_number)
                                 .join(Invoice, Invoice.id == PoAllocation.invoice_id).where(PoAllocation.po_id == po.id)
                                 .order_by(PoAllocation.id)).all()
        out["po"] = {
            "po_number": po.po_number, "status": po.status, "taxable_total": _dec(po.taxable_total), "currency": po.currency,
            "price_tolerance_pct": _dec(po.price_tolerance_pct),
            "lines": [{"po_item_id": it.id, "line_no": it.line_no, "item_code": it.item_code, "description": it.description,
                       "hsn_sac": it.hsn_sac, "quantity": _dec(it.quantity), "uom": it.uom, "unit_price": _dec(it.unit_price)}
                      for it in po.items],
            "receipts": [{"grn_number": g.grn_number, "receipt_date": g.receipt_date, "status": g.status,
                          "items": [{"po_item_id": gi.po_item_id, "received": _dec(gi.received_qty), "accepted": _dec(gi.accepted_qty)}
                                    for gi in g.items]}
                         for g in db.scalars(select(GoodsReceipt).where(GoodsReceipt.po_id == po.id).order_by(GoodsReceipt.receipt_date))],
            # amount = the invoice's own taxable value; amount_at_po_price = allocated quantities × PO prices
            # (the measure cumulative PO usage is decided on — see repositories/allocation_repo.py)
            "allocations": [{"invoice_id": a.invoice_id, "public_id": pid, "invoice_number": num, "status": a.status,
                             "amount": _dec(a.amount), "amount_at_po_price": _at_po_price(po, a.line_quantities),
                             "line_quantities": a.line_quantities} for a, pid, num in allocations],
        }
    return out


def _at_po_price(po, line_quantities) -> str:
    from decimal import Decimal

    prices = {it.id: it.unit_price for it in po.items}
    total = sum((Decimal(q) * prices.get(int(i), Decimal("0")) for i, q in (line_quantities or {}).items()), Decimal("0"))
    return str(total.quantize(Decimal("0.01")))


def po_position(rec, alloc) -> dict[str, Any]:
    """How this invoice stands against its PO, computed here (Decimal) so no client recomputes it.
    `remaining_after` is the PO balance after this invoice's *allocation*: when nothing was reserved
    (overbilled, probable duplicate, rejected) it is the balance unchanged, and `excess_over_po` says by
    how much the invoice would exceed the PO."""
    from decimal import Decimal

    po_value = rec.po_value or Decimal("0")
    prior = rec.previously_allocated or Decimal("0")
    this = rec.this_invoice_amount or Decimal("0")
    excess = max(Decimal("0"), prior + this - po_value) if rec.po_value is not None else Decimal("0")
    held = alloc is not None and alloc.status in ("reserved", "committed")
    return {"excess_over_po": str(excess.quantize(Decimal("0.01"))), "balance_reserved": held,
            "allocation_status": alloc.status if alloc else None}


class NotDuplicateBody(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


@router.post("/invoices/{invoice_id}/confirm-not-duplicate", tags=["review"])
def confirm_not_duplicate_route(invoice_id: int, body: NotDuplicateBody,
                                user: User = Depends(require_roles("reviewer", "admin"))) -> dict[str, Any]:
    """Reviewer clears a probable duplicate; the PO reservation is then attempted. The invoice stays PENDING."""
    from app.services.duplicate_review import DuplicateReviewError, confirm_not_duplicate

    try:
        return confirm_not_duplicate(invoice_id, user, body.reason)
    except DuplicateReviewError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
