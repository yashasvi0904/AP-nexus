"""Upload and document endpoints (Stage 1 — ingestion)."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import get_current_user, require_roles
from app.db.session import get_db, get_write_db
from app.models import InvoiceDocument, ProcessingJob, User
from app.schemas.api import BulkUploadResult, DocumentOut, JobOut, Page, UploadResult
from app.services.ingestion import IngestResult, ingest_upload
from app.workflow import runner

router = APIRouter(tags=["documents"])

MEDIA_TYPES = {"pdf": "application/pdf", "png": "image/png", "jpeg": "image/jpeg"}
CHUNK = 1024 * 1024


async def _read_limited(upload: UploadFile, limit: int) -> bytes:
    """Read at most limit+1 bytes so an oversized upload can't exhaust memory."""
    buf = bytearray()
    while chunk := await upload.read(CHUNK):
        buf.extend(chunk)
        if len(buf) > limit:
            break
    return bytes(buf[: limit + 1])


def _start_processing(db: Session, res: IngestResult) -> None:
    """Hand accepted uploads to the pipeline (background worker; inline in tests)."""
    if res.validation.accepted:
        runner.submit(res.job.id)
        db.refresh(res.job)
        db.refresh(res.document)
    # End the read transaction the refresh opened. A background worker commits while this request may still
    # ingest the next file (bulk upload); writing on a stale WAL snapshot would fail with "database is locked".
    db.commit()


def _to_result(res: IngestResult) -> UploadResult:
    return UploadResult(
        filename=res.document.original_filename,
        accepted=res.validation.accepted,
        document=DocumentOut.model_validate(res.document),
        job=JobOut.model_validate(res.job),
        warnings=res.validation.warnings,
    )


@router.post("/invoices/upload", response_model=UploadResult, status_code=status.HTTP_202_ACCEPTED,
             responses={422: {"model": UploadResult, "description": "File rejected as an upload (not a financial decision)"}})
async def upload_invoice(
    file: UploadFile = File(...),
    db: Session = Depends(get_write_db),
    user: User = Depends(require_roles("admin", "ap_clerk", "reviewer")),
):
    settings = get_settings()
    content = await _read_limited(file, settings.max_upload_bytes)
    res = ingest_upload(db, settings, filename=file.filename, content=content, declared_mime=file.content_type,
                        source="upload", uploaded_by=user.username)
    _start_processing(db, res)
    result = _to_result(res)
    if not result.accepted:
        return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, content=result.model_dump(mode="json"))
    return result


@router.post("/invoices/bulk-upload", response_model=BulkUploadResult, status_code=status.HTTP_202_ACCEPTED)
async def bulk_upload(
    files: list[UploadFile] = File(...),
    db: Session = Depends(get_write_db),
    user: User = Depends(require_roles("admin", "ap_clerk", "reviewer")),
):
    settings = get_settings()
    if len(files) > settings.max_bulk_files:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"At most {settings.max_bulk_files} files per bulk upload")
    results = []
    for f in files:  # each file is its own transaction: one bad file never blocks the others
        content = await _read_limited(f, settings.max_upload_bytes)
        res = ingest_upload(db, settings, filename=f.filename, content=content, declared_mime=f.content_type,
                            source="bulk", uploaded_by=user.username)
        _start_processing(db, res)
        results.append(_to_result(res))
    accepted = sum(r.accepted for r in results)
    return BulkUploadResult(total=len(results), accepted=accepted, rejected=len(results) - accepted, results=results)


@router.get("/documents", response_model=Page)
def list_documents(
    validation_status: str | None = Query(None, pattern="^(accepted|rejected)$"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    q = select(InvoiceDocument)
    if validation_status:
        q = q.where(InvoiceDocument.validation_status == validation_status)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.scalars(q.order_by(InvoiceDocument.id.desc()).limit(limit).offset(offset)).all()
    return Page(total=total, items=[DocumentOut.model_validate(r) for r in rows])


@router.get("/documents/{document_id}", response_model=dict)
def get_document(document_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    doc = db.get(InvoiceDocument, document_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    jobs = db.scalars(select(ProcessingJob).where(ProcessingJob.document_id == doc.id).order_by(ProcessingJob.created_at)).all()
    return {"document": DocumentOut.model_validate(doc).model_dump(mode="json"),
            "jobs": [JobOut.model_validate(j).model_dump(mode="json") for j in jobs]}


@router.get("/documents/{document_id}/file")
def get_document_file(document_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    doc = db.get(InvoiceDocument, document_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    if doc.validation_status != "accepted" or not doc.storage_path:
        # Rejected uploads stay in quarantine and are never served back.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No viewable file for this document (rejected upload)")
    storage = get_settings().storage_dir.resolve()
    path = (storage / doc.storage_path).resolve()
    if not path.is_relative_to(storage) or not path.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Stored file missing")
    return FileResponse(Path(path), media_type=MEDIA_TYPES.get(doc.detected_type or "", "application/octet-stream"),
                        headers={"Content-Disposition": f'inline; filename="{doc.safe_filename}"',
                                 "X-Content-Type-Options": "nosniff"})
