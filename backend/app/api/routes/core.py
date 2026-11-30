"""Health, jobs, invoice queue, master data, exception memory, config, audit, demo reset."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.security import get_current_user, require_roles
from app.db.session import get_db, get_write_db
from app.models import AuditLog, ExceptionMemory, Invoice, InvoiceDocument, ProcessingJob, PurchaseOrder, TaxReference, User, Vendor
from app.schemas.api import (
    AuditOut,
    ConfigOut,
    ConfigUpdate,
    ExceptionMemoryOut,
    InvoiceListItem,
    JobOut,
    Page,
    PoOut,
    TaxRefOut,
    UserOut,
    VendorOut,
)
from app.seed.loader import load_company, reset_demo
from app.services import config_service
from app.services.config_service import ConfigError

router = APIRouter()


# --- Health ------------------------------------------------------------------------------
@router.get("/health", tags=["system"])
def health(db: Session = Depends(get_db)) -> dict[str, Any]:
    db.execute(text("SELECT 1"))
    settings = get_settings()
    return {"status": "ok", "environment": settings.environment, "llm_provider": settings.llm_provider,
            "database": db.get_bind().dialect.name}


@router.get("/me", response_model=UserOut, tags=["system"])
def me(user: User = Depends(get_current_user)):
    return user


@router.get("/company", tags=["system"])
def company(_: User = Depends(get_current_user)) -> dict[str, Any]:
    data = load_company(get_settings().data_dir)
    return {k: v for k, v in data.items() if not k.startswith("_")}


# --- Jobs --------------------------------------------------------------------------------
@router.get("/jobs/{job_id}", response_model=JobOut, tags=["jobs"])
def get_job(job_id: str, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    job = db.get(ProcessingJob, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    return job


# --- Invoice queue -----------------------------------------------------------------------
@router.get("/invoices", response_model=Page, tags=["invoices"])
def list_invoices(
    status_filter: str | None = Query(None, alias="status", pattern="^(PROCESSING|APPROVED|PENDING|REJECTED)$"),
    vendor_id: int | None = None,
    po_number: str | None = None,
    exception: str | None = Query(None, description="Decision/exception code, e.g. PRICE_VARIANCE"),
    q: str | None = Query(None, max_length=100, description="Search invoice no., vendor name, PO"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    query = select(Invoice)
    if status_filter:
        query = query.where(Invoice.status == status_filter)
    if vendor_id:
        query = query.where(Invoice.vendor_id == vendor_id)
    if po_number:
        query = query.where(Invoice.po_number == po_number)
    if q:
        like = f"%{q}%"
        query = query.where(or_(Invoice.invoice_number.ilike(like), Invoice.vendor_name_extracted.ilike(like),
                                Invoice.po_number.ilike(like), Invoice.public_id.ilike(like)))
    rows = db.scalars(query.order_by(Invoice.id.desc())).all()
    if exception:  # JSON array filter done in Python for SQLite/Postgres portability
        rows = [r for r in rows if exception in (r.decision_codes or [])]
    total = len(rows)
    page = rows[offset: offset + limit]
    demo_docs = set(db.scalars(select(InvoiceDocument.id).where(InvoiceDocument.id.in_({r.document_id for r in page}),
                                                                InvoiceDocument.source == "demo")))
    items = []
    for r in page:
        item = InvoiceListItem.model_validate(r)
        item.is_demo = r.document_id in demo_docs
        items.append(item)
    return Page(total=total, items=items)


# --- Master data -------------------------------------------------------------------------
def _vendor_out(v: Vendor) -> VendorOut:
    out = VendorOut.model_validate(v)
    out.bank_account_masked = f"XXXX XXXX {v.bank_account_last4}" if v.bank_account_last4 else None
    return out


@router.get("/vendors", response_model=list[VendorOut], tags=["master data"])
def list_vendors(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return [_vendor_out(v) for v in db.scalars(select(Vendor).order_by(Vendor.vendor_code))]


def _po_out(po: PurchaseOrder) -> PoOut:
    out = PoOut.model_validate(po)
    out.vendor_code = po.vendor.vendor_code
    out.vendor_name = po.vendor.legal_name
    return out


@router.get("/purchase-orders", response_model=list[PoOut], tags=["master data"])
def list_pos(vendor_id: int | None = None, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    q = select(PurchaseOrder).options(selectinload(PurchaseOrder.items), selectinload(PurchaseOrder.receipts),
                                      selectinload(PurchaseOrder.vendor))
    if vendor_id:
        q = q.where(PurchaseOrder.vendor_id == vendor_id)
    return [_po_out(p) for p in db.scalars(q.order_by(PurchaseOrder.po_number))]


@router.get("/purchase-orders/{po_number}", response_model=PoOut, tags=["master data"])
def get_po(po_number: str, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number == po_number))
    if po is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "PO not found")
    return _po_out(po)


@router.get("/tax-reference", response_model=list[TaxRefOut], tags=["master data"])
def list_tax_reference(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return db.scalars(select(TaxReference).order_by(TaxReference.code)).all()


# --- Exception memory (read; write paths arrive in Phase 5) -----------------------------
@router.get("/exceptions", response_model=list[ExceptionMemoryOut], tags=["exception memory"])
def list_exceptions(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    out = []
    for r in db.scalars(select(ExceptionMemory).order_by(ExceptionMemory.approved_at.desc())):
        from app.repositories.memory_usage_repo import utilisation

        item = ExceptionMemoryOut.model_validate(r)
        item.label = f"EXM-{r.id:04d}"
        item.utilisation = utilisation(db, r)
        out.append(item)
    return out


@router.get("/exceptions/{memory_id}", response_model=ExceptionMemoryOut, tags=["exception memory"])
def get_exception(memory_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    rec = db.get(ExceptionMemory, memory_id)
    if rec is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Exception memory record not found")
    return rec


# --- Configuration -----------------------------------------------------------------------
@router.get("/config", response_model=list[ConfigOut], tags=["configuration"])
def get_config(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return config_service.list_active(db)


@router.get("/config/{key}/history", response_model=list[ConfigOut], tags=["configuration"])
def get_config_history(key: str, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    rows = config_service.history(db, key)
    if not rows:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown configuration key")
    return rows


@router.put("/config/{key}", response_model=ConfigOut, tags=["configuration"])
def update_config(key: str, body: ConfigUpdate, db: Session = Depends(get_write_db),
                  user: User = Depends(require_roles("admin"))):
    try:
        row = config_service.set_value(db, key, body.value, changed_by=user.username, reason=body.reason)
    except ConfigError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    db.commit()
    return row


# --- Audit -------------------------------------------------------------------------------
@router.get("/audit", response_model=Page, tags=["audit"])
def list_audit(
    event_type: str | None = None,
    document_id: int | None = None,
    job_id: str | None = None,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    q = select(AuditLog)
    if event_type:
        q = q.where(AuditLog.event_type == event_type)
    if document_id:
        q = q.where(AuditLog.document_id == document_id)
    if job_id:
        q = q.where(AuditLog.job_id == job_id)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.scalars(q.order_by(AuditLog.id.desc()).limit(limit).offset(offset)).all()
    return Page(total=total, items=[AuditOut.model_validate(r) for r in rows])


@router.get("/audit/{invoice_id}", response_model=list[AuditOut], tags=["audit"])
def invoice_audit(invoice_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    inv = db.get(Invoice, invoice_id)
    if inv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
    # Invoice history includes the document-level events (upload, quality, OCR) that preceded it.
    return db.scalars(select(AuditLog).where(or_(AuditLog.invoice_id == invoice_id, AuditLog.document_id == inv.document_id))
                      .order_by(AuditLog.id)).all()


# --- Demo --------------------------------------------------------------------------------
@router.post("/demo/reset", tags=["demo"])
def demo_reset(db: Session = Depends(get_write_db), _: User = Depends(require_roles("admin"))) -> dict[str, Any]:
    try:
        counts = reset_demo(db, get_settings())
    except PermissionError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    return {"status": "reset", "seeded": counts}


@router.post("/demo/seed-history", tags=["demo"])
def demo_seed_history(_: User = Depends(require_roles("admin"))) -> dict[str, Any]:
    """Idempotently process EC-4 invoices 1 and 2 (PO-2026-0501) as demo history through the real pipeline."""
    from app.seed.demo_history import seed_ec4_history

    try:
        return seed_ec4_history(get_settings())
    except PermissionError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
