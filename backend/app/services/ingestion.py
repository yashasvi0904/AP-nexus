"""Stage 1 — Invoice ingestion.

Decides whether an uploaded file is a *processable document*. This is deliberately separate
from the financial decision: a corrupted or password-protected file is rejected *as an upload*
with a corrective action, and no invoice record or financial status is ever created for it (EC-8).

Every upload — accepted or not — gets an `invoice_documents` row, a stored copy (accepted files
in `documents/`, rejected ones in `quarantine/`, never served back), a SHA-256 and audit events.
"""
from __future__ import annotations

import hashlib
import io
import logging
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import fitz  # PyMuPDF
from PIL import Image, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import memory
from app.core.config import Settings
from app.db.base import utcnow
from app.models import InvoiceDocument, ProcessingJob
from app.services import audit
from app.utils.files import ALLOWED_EXTENSIONS, KIND_LABELS, SUPPORTED_KINDS, extension_of, sanitize_filename, sniff_kind
from app.workflow.stages import initial_stage_states

log = logging.getLogger("apnexus.ingestion")

MAX_IMAGE_PIXELS = 60_000_000  # ~ A4 at 1000 dpi; larger is either a decompression bomb or absurd
BLANK_INK_RATIO = 0.002        # < 0.2% "ink" pixels and no text → blank page
_DECODE_LOCK = threading.Lock()  # see validate_file

# code -> (reason, corrective action)
REJECTION_CATALOGUE: dict[str, tuple[str, str]] = {
    "FILE_EMPTY": ("The file is empty (0 bytes).", "Re-attach the invoice file; the upload contained no data."),
    "FILE_TOO_LARGE": ("The file exceeds the {limit} MB upload limit.", "Ask the vendor for a compressed PDF or a lower-resolution scan."),
    "FILE_UNSUPPORTED_TYPE": ("Unsupported file type: the content is a {kind}.",
                              "Send the invoice as a PDF, JPG or PNG. Office documents must be exported/printed to PDF first."),
    "FILE_CORRUPTED": ("The {kind} is corrupted and cannot be opened ({detail}).", "Ask the vendor to re-export and resend the invoice."),
    "FILE_ENCRYPTED": ("The PDF is password-protected.", "Ask the vendor to resend the invoice without a password, or share the password through a secure channel."),
    "FILE_NO_PAGES": ("The PDF contains no pages.", "Ask the vendor to re-export and resend the invoice."),
    "FILE_TOO_MANY_PAGES": ("The PDF has {pages} pages, above the {limit}-page limit.", "Split the file into individual invoices before uploading."),
    "FILE_BLANK": ("The document appears to be blank (no text and no visible content).", "Check the scanner/export settings and resend the invoice."),
    "IMAGE_TOO_LARGE": ("The image is {pixels:,} pixels, above the safe processing limit.", "Rescan at 200–300 DPI and resend."),
}

STORED_EXT = {"pdf": ".pdf", "png": ".png", "jpeg": ".jpg"}


@dataclass
class FileValidation:
    accepted: bool
    detected_type: str
    code: str | None = None
    reason: str | None = None
    corrective_action: str | None = None
    page_count: int | None = None
    has_text_layer: bool | None = None
    warnings: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)


def _reject(code: str, detected_type: str, details: dict | None = None, **fmt: Any) -> FileValidation:
    reason, action = REJECTION_CATALOGUE[code]
    return FileValidation(accepted=False, detected_type=detected_type, code=code, reason=reason.format(**fmt),
                          corrective_action=action, details=details or {})


def _validate_pdf(content: bytes, max_pages: int) -> FileValidation:
    details: dict[str, Any] = {}
    warnings: list[str] = []
    try:
        doc = fitz.open(stream=content, filetype="pdf")
    except Exception as exc:  # PyMuPDF raises various error types for broken files
        return _reject("FILE_CORRUPTED", "pdf", {"error": str(exc)}, kind="PDF", detail="the file structure is unreadable")
    try:
        if doc.needs_pass:
            return _reject("FILE_ENCRYPTED", "pdf")
        if doc.page_count == 0:
            return _reject("FILE_NO_PAGES", "pdf")
        if doc.page_count > max_pages:
            return _reject("FILE_TOO_MANY_PAGES", "pdf", pages=doc.page_count, limit=max_pages)
        if doc.is_repaired:
            warnings.append("The PDF structure was damaged and was automatically repaired; verify the content carefully.")
        if b"/JavaScript" in content or b"/Launch" in content:
            warnings.append("The PDF contains active content (JavaScript/launch actions). It is processed as static content only.")

        pages: list[dict[str, Any]] = []
        for index in range(doc.page_count):
            try:
                page = doc.load_page(index)
                text = page.get_text("text") or ""
                pix = page.get_pixmap(dpi=30, colorspace=fitz.csGRAY)
            except Exception as exc:
                return _reject("FILE_CORRUPTED", "pdf", {"error": str(exc), "page": index + 1},
                               kind="PDF", detail=f"page {index + 1} cannot be rendered")
            finally:
                memory.empty_pdf_cache()  # even a 30-dpi thumbnail caches the full decoded scan
            samples = pix.samples
            ink = sum(1 for b in samples if b < 200) / max(len(samples), 1)
            chars = len(text.strip())
            pages.append({"page": index + 1, "text_chars": chars, "ink_ratio": round(ink, 4),
                          "blank": chars < 5 and ink < BLANK_INK_RATIO})
        details["pages"] = pages
        if all(p["blank"] for p in pages):
            return _reject("FILE_BLANK", "pdf", details)
        blank_pages = [p["page"] for p in pages if p["blank"]]
        if blank_pages:
            warnings.append(f"Blank page(s) ignored: {', '.join(map(str, blank_pages))}.")
        has_text = any(p["text_chars"] >= 20 for p in pages)
        if not has_text:
            details["note"] = "No text layer — scanned document; OCR will be required."
        return FileValidation(accepted=True, detected_type="pdf", page_count=doc.page_count, has_text_layer=has_text,
                              warnings=warnings, details=details)
    finally:
        doc.close()


def _validate_image(content: bytes, kind: str, max_image_pixels: int) -> FileValidation:
    label = "PNG image" if kind == "png" else "JPEG image"
    try:
        with Image.open(io.BytesIO(content)) as probe:
            width, height = probe.size
            if width * height > max_image_pixels:
                return _reject("IMAGE_TOO_LARGE", kind, {"width": width, "height": height}, pixels=width * height)
            probe.verify()  # structural check (checksums/chunks)
        with Image.open(io.BytesIO(content)) as img:
            img.load()  # full decode — catches truncated files
            gray = img.convert("L")
            hist = gray.histogram()
            total = width * height
            ink = sum(hist[:200]) / max(total, 1)
            dpi = img.info.get("dpi")
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        return _reject("FILE_CORRUPTED", kind, {"error": str(exc)}, kind=label, detail="image data is damaged or truncated")
    details = {"width": width, "height": height, "ink_ratio": round(ink, 4),
               "dpi": [round(float(v)) for v in dpi] if dpi else None}
    if ink < BLANK_INK_RATIO:
        return _reject("FILE_BLANK", kind, details)
    return FileValidation(accepted=True, detected_type=kind, page_count=1, has_text_layer=False, details=details)


def validate_file(filename: str, content: bytes, *, max_bytes: int, max_pages: int,
                  max_image_pixels: int = MAX_IMAGE_PIXELS) -> FileValidation:
    """Pure function: is this file a processable invoice document? No I/O, no DB."""
    size = len(content)
    if size == 0:
        return _reject("FILE_EMPTY", "unknown")
    kind = sniff_kind(content[:2048])
    if size > max_bytes:
        return _reject("FILE_TOO_LARGE", kind, {"size": size}, limit=max_bytes // (1024 * 1024))
    if kind not in SUPPORTED_KINDS:
        return _reject("FILE_UNSUPPORTED_TYPE", kind, {"extension": extension_of(filename)}, kind=KIND_LABELS.get(kind, kind))

    # One decode at a time: an image is fully decoded here (≈50 MB for 12 MP), and parallel uploads on top of a
    # running OCR job exceeded 512 MB on the Render profile. Validation takes well under a second per file.
    with _DECODE_LOCK:
        result = _validate_pdf(content, max_pages) if kind == "pdf" else _validate_image(content, kind, max_image_pixels)

    ext = extension_of(filename)
    declared = ALLOWED_EXTENSIONS.get(ext)
    if result.accepted and declared != kind:
        result.warnings.append(
            f"File extension '{ext or '(none)'}' does not match its content ({KIND_LABELS[kind]}); processed by content."
        )
    result.details["extension"] = ext
    return result


@dataclass
class IngestResult:
    document: InvoiceDocument
    job: ProcessingJob
    validation: FileValidation


def _write_atomic(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(content)
    tmp.replace(path)


def ingest_upload(
    db: Session,
    settings: Settings,
    *,
    filename: str | None,
    content: bytes,
    declared_mime: str | None = None,
    source: str = "upload",
    uploaded_by: str | None = None,
) -> IngestResult:
    """Validate, store and register one uploaded file. Commits its own transaction."""
    original_name = (filename or "upload")[:255]
    sha = hashlib.sha256(content).hexdigest()
    validation = validate_file(original_name, content, max_bytes=settings.max_upload_bytes, max_pages=settings.max_pdf_pages,
                               max_image_pixels=settings.max_image_pixels)

    document = InvoiceDocument(
        original_filename=original_name,
        safe_filename=sanitize_filename(original_name),
        sha256=sha,
        file_size=len(content),
        declared_mime=(declared_mime or None),
        detected_type=validation.detected_type,
        page_count=validation.page_count,
        has_text_layer=validation.has_text_layer,
        source=source,
        uploaded_by=uploaded_by,
        validation_status="accepted" if validation.accepted else "rejected",
        validation_code=validation.code,
        validation_reason=validation.reason,
        corrective_action=validation.corrective_action,
        # a COPY of the list: appending to validation.warnings later must register as a change (JSON column)
        validation_details={**validation.details, "warnings": list(validation.warnings)},
    )
    db.add(document)
    db.flush()  # assigns document.id

    written: Path | None = None
    try:
        now = utcnow()
        if validation.accepted:
            rel = Path("documents") / f"{now:%Y}" / f"{now:%m}" / f"{document.id:06d}_{sha[:12]}{STORED_EXT[validation.detected_type]}"
            previous = db.scalar(
                select(InvoiceDocument)
                .where(InvoiceDocument.sha256 == sha, InvoiceDocument.id != document.id,
                       InvoiceDocument.validation_status == "accepted")
                .order_by(InvoiceDocument.id)
                .limit(1)
            )
            if previous is not None:
                document.first_seen_document_id = previous.id
                validation.warnings.append(
                    f"Identical file content was already uploaded as document #{previous.id} "
                    f"('{previous.original_filename}', {previous.uploaded_at:%d %b %Y %H:%M} UTC). "
                    "Duplicate detection will evaluate this invoice."
                )
                document.validation_details = {**validation.details, "warnings": list(validation.warnings)}
        elif len(content) <= settings.max_upload_bytes:
            rel = Path("quarantine") / f"{document.id:06d}_{sha[:12]}.bin"
        else:
            rel = None  # too large to keep; hash and metadata are recorded

        if rel is not None:
            written = settings.storage_dir / rel
            _write_atomic(written, content)
            document.storage_path = rel.as_posix()

        stages = initial_stage_states()
        ingest_stage = stages[0]
        ingest_stage.update(started_at=now.isoformat(), finished_at=utcnow().isoformat(), duration_ms=0)
        if validation.accepted:
            ingest_stage["status"] = "warning" if validation.warnings else "passed"
            ingest_stage["summary"] = (
                f"{KIND_LABELS[validation.detected_type]}, {validation.page_count} page(s), "
                f"{'text layer present' if validation.has_text_layer else 'scanned (no text layer)'}"
            )
            job_status = "queued"
        else:
            ingest_stage["status"] = "failed"
            ingest_stage["summary"] = validation.reason
            for s in stages[1:]:
                s["status"] = "skipped"
                s["summary"] = "Not run: the file is not a processable document."
            job_status = "rejected"

        job = ProcessingJob(id=str(uuid.uuid4()), document_id=document.id, status=job_status,
                            current_stage="ingest", stages=stages,
                            finished_at=None if validation.accepted else utcnow())
        db.add(job)

        audit.record(db, "document_received", f"Received '{original_name}' ({len(content):,} bytes, source={source})",
                     document_id=document.id, job_id=job.id, stage="ingest", actor=uploaded_by or "system",
                     data={"sha256": sha, "declared_mime": declared_mime, "detected_type": validation.detected_type})
        if validation.accepted:
            audit.record(db, "document_accepted", f"Document accepted: {ingest_stage['summary']}",
                         document_id=document.id, job_id=job.id, stage="ingest",
                         data={"warnings": validation.warnings, "page_count": validation.page_count})
        else:
            audit.record(db, "document_rejected", f"Upload rejected [{validation.code}]: {validation.reason}",
                         document_id=document.id, job_id=job.id, stage="ingest",
                         data={"code": validation.code, "corrective_action": validation.corrective_action,
                               "details": validation.details})
        db.commit()
    except Exception:
        db.rollback()
        if written is not None and written.exists():
            written.unlink(missing_ok=True)
        raise

    log.info("ingested document", extra={"data": {"document_id": document.id, "status": document.validation_status,
                                                  "code": validation.code}})
    return IngestResult(document=document, job=job, validation=validation)
