"""Background execution of processing jobs.

Uploads return immediately with a job ID; a small worker pool runs the pipeline. Jobs are claimed
atomically (queued → running) so a job can never be processed twice concurrently. On startup,
queued jobs are resumed and jobs interrupted mid-run are marked failed (they can be re-processed).
"""
from __future__ import annotations

import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select

from app.core.config import get_settings
from app.core.memory import release_memory
from app.db.base import utcnow
from app.db.session import SessionLocal
from app.models import Invoice, InvoiceDocument, ProcessingJob
from app.services import audit
from app.workflow.orchestrator import run_job
from app.workflow.stages import initial_stage_states

log = logging.getLogger("apnexus.runner")

_executor: ThreadPoolExecutor | None = None
_lock = threading.Lock()


def _pool() -> ThreadPoolExecutor:
    global _executor
    with _lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=get_settings().worker_threads, thread_name_prefix="apn-worker")
        return _executor


def _run_and_release(job_id: str) -> None:
    try:
        run_job(job_id)
    finally:
        release_memory()  # return the job's page images / OCR buffers to the OS (see app/core/memory.py)


def submit(job_id: str) -> None:
    if get_settings().process_inline:
        _run_and_release(job_id)
    else:
        _pool().submit(_run_and_release, job_id)


def recover_jobs() -> dict[str, int]:
    """Startup recovery. Nothing is in flight when this runs, so:
      * running jobs were interrupted → failed;
      * any invoice still PROCESSING (from an interrupted job, or an interrupted re-evaluation whose
        job finished long ago) is orphaned → PENDING / PROCESSING_ERROR, its stage marked crashed, its
        side effects (PO reservation, exception-memory uses) released, and a review task opened —
        the same path as an in-process failure, so it is never left invisible or holding PO balance;
      * queued jobs are resumed (their invoices are left alone)."""
    from app.services.failure_cleanup import release_invoice_effects
    from app.workflow.orchestrator import _open_error_reviews

    reason = "Interrupted by a server restart"
    with SessionLocal() as db:
        interrupted = db.scalars(select(ProcessingJob).where(ProcessingJob.status == "running")).all()
        for job in interrupted:
            job.status, job.error, job.finished_at = "failed", f"{reason} — use re-process", utcnow()
            audit.record(db, "job_failed", "Job interrupted by server restart", document_id=job.document_id, job_id=job.id)
        queued = [j.id for j in db.scalars(select(ProcessingJob).where(ProcessingJob.status == "queued"))]
        orphans = db.scalars(select(Invoice).where(Invoice.status == "PROCESSING", Invoice.job_id.not_in(queued or [""]))).all()
        orphan_ids = []
        for inv in orphans:
            pipeline = [dict(s) for s in inv.pipeline or []]
            crashed_at = next((s["key"] for s in pipeline if s["status"] == "running"), None)
            for s in pipeline:
                if s["key"] == crashed_at:
                    s.update(status="failed", summary=f"Internal error: {reason.lower()}")
                elif s["status"] in ("pending", "running"):
                    s.update(status="skipped", summary="Not run: processing was interrupted")
            inv.pipeline = pipeline
            inv.status, inv.decision_codes = "PENDING", ["PROCESSING_ERROR"]
            inv.status_reason = f"{reason}{f' during stage {crashed_at!r}' if crashed_at else ''}; manual review required."
            inv.recommended_action = "Re-process the document, or review the invoice manually."
            inv.decided_by, inv.decided_at = "system", utcnow()
            audit.record(db, "invoice_processing_error", f"{inv.public_id}: {reason.lower()}", invoice_id=inv.id,
                         document_id=inv.document_id, job_id=inv.job_id, stage=crashed_at)
            orphan_ids.append(inv.id)
        db.commit()
    if orphan_ids:
        release_invoice_effects(orphan_ids, reason=reason.lower())
        _open_error_reviews(orphan_ids)
    for job_id in queued:
        submit(job_id)
    return {"resumed": len(queued), "interrupted": len(interrupted), "orphaned_invoices": len(orphan_ids)}


class ReprocessError(ValueError):
    pass


def reprocess_document(document_id: int, actor: str, reason: str) -> str:
    """Run the pipeline again on a stored document. Previous invoice records from it are kept but
    marked SUPERSEDED (never deleted) so the audit trail shows both runs."""
    with SessionLocal() as db:
        doc = db.get(InvoiceDocument, document_id)
        if doc is None or doc.validation_status != "accepted" or not doc.storage_path:
            raise ReprocessError("Only accepted, stored documents can be re-processed")
        if db.scalar(select(ProcessingJob).where(ProcessingJob.document_id == document_id,
                                                 ProcessingJob.status.in_(("queued", "running")))):
            raise ReprocessError("This document is already being processed")
        prior = db.scalars(select(Invoice).where(Invoice.document_id == document_id, Invoice.status != "SUPERSEDED")).all()
        locked = [i.public_id for i in prior if i.status in ("APPROVED", "REJECTED")]
        if locked:
            raise ReprocessError(f"Cannot re-process: {', '.join(locked)} already has a final decision")
        from app.repositories.allocation_repo import release_for_invoices

        released = release_for_invoices(db, [i.id for i in prior], f"Released: invoice superseded by re-processing ({reason})")
        from app.repositories.memory_usage_repo import release_for_invoices as release_memory_uses

        release_memory_uses(db, [i.id for i in prior], "released", f"invoice superseded by re-processing ({reason})")
        for inv in prior:
            old = inv.status
            inv.status, inv.payable_key = "SUPERSEDED", None
            audit.record(db, "status_changed", f"{inv.public_id}: {old} → SUPERSEDED (document re-processed: {reason})",
                         invoice_id=inv.id, document_id=document_id, actor=actor)
        stages = initial_stage_states()
        stages[0].update(status="passed", summary="Re-processing the stored original (already validated at upload)")
        job = ProcessingJob(id=str(uuid.uuid4()), document_id=document_id, status="queued", current_stage="ingest", stages=stages)
        db.add(job)
        audit.record(db, "reprocess_requested", f"Re-processing requested: {reason} ({released} PO reservation(s) released)",
                     document_id=document_id, job_id=job.id, actor=actor)
        db.commit()
        job_id = job.id
    submit(job_id)
    return job_id
