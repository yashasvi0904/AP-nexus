"""Endpoints the dashboard needs beyond the domain API: run history, demo samples, dev personas.

Demo samples and personas are development conveniences for the live demo. Both are refused when
`APN_ENVIRONMENT=prod`; personas are also refused when `APN_REQUIRE_AUTH=true` (real identity then).
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import get_current_user, require_roles
from app.db.session import get_db, get_write_db
from app.models import Invoice, InvoiceDocument, ProcessingJob, User
from app.services.ingestion import ingest_upload
from app.workflow import runner

router = APIRouter()


def _dec(v):
    return str(v) if v is not None else None


# ---------------------------------------------------------------------------- run history
@router.get("/jobs", tags=["jobs"])
def list_jobs(limit: int = Query(30, ge=1, le=200), db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict[str, Any]:
    """Recent processing runs (newest first) with their document and resulting invoices."""
    jobs = db.scalars(select(ProcessingJob).order_by(ProcessingJob.created_at.desc()).limit(limit)).all()
    doc_ids = {j.document_id for j in jobs}
    docs = {d.id: d for d in db.scalars(select(InvoiceDocument).where(InvoiceDocument.id.in_(doc_ids or {0})))}
    invs: dict[str, list[Invoice]] = {}
    for i in db.scalars(select(Invoice).where(Invoice.job_id.in_([j.id for j in jobs] or [""])).order_by(Invoice.id)):
        invs.setdefault(i.job_id, []).append(i)
    items = []
    for j in jobs:
        d = docs.get(j.document_id)
        dur = int((j.finished_at - j.started_at).total_seconds() * 1000) if j.finished_at and j.started_at else None
        items.append({
            "id": j.id, "status": j.status, "current_stage": j.current_stage, "error": j.error,
            "created_at": j.created_at, "started_at": j.started_at, "finished_at": j.finished_at, "duration_ms": dur,
            "document": {"id": d.id, "filename": d.original_filename, "type": d.detected_type, "pages": d.page_count,
                         "validation_status": d.validation_status, "validation_code": d.validation_code,
                         "validation_reason": d.validation_reason, "uploaded_by": d.uploaded_by, "source": d.source} if d else None,
            "invoices": [{"id": i.id, "public_id": i.public_id, "status": i.status, "decision_codes": i.decision_codes,
                          "invoice_number": i.invoice_number, "grand_total": _dec(i.grand_total)} for i in invs.get(j.id, [])],
        })
    return {"total": len(items), "items": items}


# ---------------------------------------------------------------------------- reconciliation centre
@router.get("/reconciliations", tags=["invoices"])
def list_reconciliations(limit: int = Query(200, ge=1, le=1000), db: Session = Depends(get_db),
                         _: User = Depends(get_current_user)) -> dict[str, Any]:
    """Latest three-way-match result per invoice (stored by the pipeline — nothing recomputed here)."""
    from app.api.routes.processing import po_position
    from app.models import InvoiceCheck, PoAllocation, PurchaseOrder, ReconciliationResult, Vendor
    from app.services.decision_engine import latest_run

    recs = db.scalars(select(ReconciliationResult).order_by(ReconciliationResult.id.desc())).all()
    seen: set[int] = set()
    items = []
    for r in recs:
        if r.invoice_id in seen:
            continue
        seen.add(r.invoice_id)
        inv = db.get(Invoice, r.invoice_id)
        if inv is None or inv.status == "SUPERSEDED":
            continue
        po = db.get(PurchaseOrder, r.po_id) if r.po_id else None
        alloc = db.scalar(select(PoAllocation).where(PoAllocation.invoice_id == inv.id))
        run = latest_run(db, inv.id)
        open_codes = sorted({c.finding_code for c in db.scalars(select(InvoiceCheck).where(
            InvoiceCheck.invoice_id == inv.id, InvoiceCheck.run_no == run, InvoiceCheck.stage.in_(("po_match", "grn_match")),
            InvoiceCheck.finding_code.is_not(None), InvoiceCheck.result != "pass", InvoiceCheck.resolved_by.is_(None)))})
        resolved = sorted({c.finding_code for c in db.scalars(select(InvoiceCheck).where(
            InvoiceCheck.invoice_id == inv.id, InvoiceCheck.run_no == run, InvoiceCheck.stage.in_(("po_match", "grn_match")),
            InvoiceCheck.resolved_by.is_not(None)))})
        vendor = db.get(Vendor, inv.vendor_id) if inv.vendor_id else None
        items.append({
            "invoice_id": inv.id, "public_id": inv.public_id, "invoice_number": inv.invoice_number, "status": inv.status,
            "vendor": vendor.legal_name if vendor else inv.vendor_name_extracted, "po_number": po.po_number if po else inv.po_number,
            "match_status": r.status, "match_type": r.match_type, "po_identification": r.po_identification,
            "po_value": _dec(r.po_value), "previously_allocated": _dec(r.previously_allocated),
            "this_invoice_at_po_price": _dec(r.this_invoice_amount), "remaining_after": _dec(r.remaining_after),
            "invoice_total": _dec(inv.grand_total), "mapping_confidence": r.mapping_confidence, **po_position(r, alloc),
            "lines": len(r.line_comparisons or []),
            "lines_matched": sum(1 for lc in (r.line_comparisons or []) if lc.get("match") in ("matched", "bundled")),
            "allocation": alloc.status if alloc else None, "open_findings": open_codes, "resolved_findings": resolved,
            "summary": r.summary,
        })
        if len(items) >= limit:
            break
    return {"total": len(items), "items": items}


# ---------------------------------------------------------------------------- workflow graph (LangGraph)
@router.get("/workflow/graph", tags=["system"])
def workflow_graph(_: User = Depends(get_current_user)) -> dict[str, Any]:
    """Describe the configured workflow without loading an unused engine."""
    if get_settings().workflow_engine == "inline":
        from app.workflow.orchestrator import describe_inline_workflow

        return describe_inline_workflow()
    from app.workflow.graph import describe

    return describe()


# ---------------------------------------------------------------------------- rules catalogue (read-only)
@router.get("/rules", tags=["decisions"])
def rules_catalogue(_: User = Depends(get_current_user)) -> dict[str, Any]:
    """What each finding code means for a decision — the UI shows these labels instead of keeping its own copy."""
    from app.rules.approval_rules import RULES

    return {"default_category": "blocking",
            "rules": {code: {"category": r.category, "label": r.label, "actions": list(r.actions), "vendor_actionable": bool(r.vendor_ask)}
                      for code, r in RULES.items()}}


# ---------------------------------------------------------------------------- demo samples
def _demo_allowed() -> None:
    if get_settings().environment == "prod":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Demo samples are disabled in production")


def _manifest() -> dict[str, dict]:
    path = get_settings().data_dir / "sample_invoices" / "manifest.json"
    if not path.exists():
        return {}
    return {f["file"]: f for f in json.loads(path.read_text(encoding="utf-8")).get("files", [])}


@router.get("/demo/samples", tags=["demo"])
def list_samples(_: User = Depends(get_current_user)) -> dict[str, Any]:
    """The synthetic demo invoices (data/sample_invoices) with their scenario and expected outcome."""
    _demo_allowed()
    folder = get_settings().data_dir / "sample_invoices"
    man = _manifest()
    items = []
    for name, f in man.items():
        p = folder / name
        if p.exists():
            items.append({"file": name, "scenario": f.get("scenario"), "expected_status": f.get("expected_status"),
                          "notes": f.get("notes"), "size": p.stat().st_size})
    return {"items": items}


@router.post("/demo/samples/{filename}", tags=["demo"], status_code=202)
def upload_sample(filename: str, db: Session = Depends(get_write_db),
                  user: User = Depends(require_roles("admin", "ap_clerk", "reviewer"))) -> dict[str, Any]:
    """Submit a demo sample exactly as if the user had uploaded it (same ingestion + pipeline)."""
    _demo_allowed()
    if filename not in _manifest():  # only files listed in the manifest — no arbitrary paths
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown sample")
    settings = get_settings()
    content = (settings.data_dir / "sample_invoices" / filename).read_bytes()
    res = ingest_upload(db, settings, filename=filename, content=content, declared_mime=None, source="upload",
                        uploaded_by=user.username)
    if res.validation.accepted:
        runner.submit(res.job.id)
        db.refresh(res.job)
        db.refresh(res.document)
    db.commit()  # end the read transaction (see documents._start_processing)
    return {"accepted": res.validation.accepted, "job_id": res.job.id, "document_id": res.document.id,
            "validation_code": res.document.validation_code, "validation_reason": res.document.validation_reason,
            "corrective_action": res.document.corrective_action, "warnings": list(res.validation.warnings)}


# ---------------------------------------------------------------------------- dev personas
@router.get("/dev/personas", tags=["system"])
def personas() -> dict[str, Any]:
    """Seeded development users (data/master/users.json) for the dashboard's role switcher.
    Only in non-production with APN_REQUIRE_AUTH=false — these are dev tokens, never real credentials."""
    s = get_settings()
    if s.environment == "prod" or s.require_auth:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not available")
    data = json.loads((s.data_dir / "master" / "users.json").read_text(encoding="utf-8"))
    return {"items": [{"username": u["username"], "full_name": u["full_name"], "role": u["role"],
                       "approval_limit": u.get("approval_limit"), "token": u["token"]} for u in data["users"]]}
