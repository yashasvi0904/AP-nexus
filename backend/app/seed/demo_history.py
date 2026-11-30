"""Demo history for EC-4 (split billing): invoices 1 and 2 of PO-2026-0501 as previously processed.

They are processed through the REAL pipeline (ingestion → extraction → validation → PO/GRN matching),
so their checks, reconciliation and PO reservations are genuine — nothing is inserted by hand. Invoice 3
can then be uploaded live to show cumulative overbilling.

* Idempotent: an invoice already present (same file hash, or same vendor GSTIN + invoice number, not
  superseded) is skipped — running it again never duplicates records.
* Clearly demo data: document source = "demo", uploaded_by = "demo-seed", plus a `demo_history_seeded`
  audit event. Refused when APN_ENVIRONMENT=prod.
* Statuses are whatever the pipeline produces. Until the decision engine (Phase 6) exists they stay
  PROCESSING with no findings and an active reservation; after Phase 6 the same seeding yields APPROVED.
"""
from __future__ import annotations

import hashlib
import logging

from sqlalchemy import select

from app.core.config import Settings
from app.db.session import SessionLocal
from app.models import Invoice, InvoiceDocument, PoAllocation
from app.services import audit
from app.services.ingestion import ingest_upload
from app.utils.normalize import normalize_invoice_number
from app.workflow.orchestrator import run_job

log = logging.getLogger("apnexus.demo")

EC4_HISTORY = [
    ("EC4_indus_inv1_IPI-0411.pdf", "24AAJFI6652R1ZO", "IPI/2026/0411"),
    ("EC4_indus_inv2_IPI-0457.pdf", "24AAJFI6652R1ZO", "IPI/2026/0457"),
]


def _existing(db, sha: str, gstin: str, number: str) -> Invoice | None:
    by_hash = db.scalar(select(Invoice).join(InvoiceDocument, InvoiceDocument.id == Invoice.document_id)
                        .where(InvoiceDocument.sha256 == sha, Invoice.status != "SUPERSEDED"))
    if by_hash is not None:
        return by_hash
    return db.scalar(select(Invoice).where(Invoice.vendor_gstin_extracted == gstin,
                                           Invoice.invoice_number_normalized == normalize_invoice_number(number),
                                           Invoice.status != "SUPERSEDED"))


def seed_ec4_history(settings: Settings) -> dict:
    if settings.environment == "prod":
        raise PermissionError("Demo history cannot be seeded in production")
    folder = settings.data_dir / "sample_invoices"
    results = []
    for filename, gstin, number in EC4_HISTORY:
        path = folder / filename
        if not path.exists():
            raise FileNotFoundError(f"{path} missing — run scripts/generate_invoices.py first")
        content = path.read_bytes()
        sha = hashlib.sha256(content).hexdigest()
        with SessionLocal() as db:
            found = _existing(db, sha, gstin, number)
            if found is not None:
                results.append({"file": filename, "action": "skipped — already present", "invoice": found.public_id,
                                "status": found.status})
                continue
            res = ingest_upload(db, settings, filename=filename, content=content, declared_mime="application/pdf",
                                source="demo", uploaded_by="demo-seed")
            job_id = res.job.id
        run_job(job_id)  # synchronous: the real pipeline
        with SessionLocal() as db:
            inv = db.scalar(select(Invoice).where(Invoice.job_id == job_id))
            alloc = db.scalar(select(PoAllocation).where(PoAllocation.invoice_id == inv.id)) if inv else None
            audit.record(db, "demo_history_seeded", f"[DEMO] {filename} processed as EC-4 history → {inv.public_id if inv else '?'}",
                         invoice_id=inv.id if inv else None, document_id=inv.document_id if inv else None, job_id=job_id,
                         actor="demo-seed", data={"allocation": alloc.status if alloc else None})
            db.commit()
            results.append({"file": filename, "action": "processed", "invoice": inv.public_id if inv else None,
                            "status": inv.status if inv else None, "decision_codes": inv.decision_codes if inv else None,
                            "allocation": {"status": alloc.status, "amount": str(alloc.amount)} if alloc else None})
    log.info("EC-4 demo history", extra={"data": {"results": results}})
    return {"po_number": "PO-2026-0501", "results": results,
            "next_step": "Upload EC4_indus_inv3_IPI-0502.pdf to see cumulative overbilling (₹15,000 over the PO)."}
