"""Uploaded files, processing jobs and extraction attempts."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, utcnow


class InvoiceDocument(Base):
    """Every upload — accepted or rejected — is recorded here. A rejected upload never
    produces an `invoices` row or a financial decision (EC-8)."""

    __tablename__ = "invoice_documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    original_filename: Mapped[str] = mapped_column(String(255))
    safe_filename: Mapped[str] = mapped_column(String(255))
    storage_path: Mapped[str | None] = mapped_column(String(500))  # relative to storage dir
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    file_size: Mapped[int] = mapped_column(Integer)
    declared_mime: Mapped[str | None] = mapped_column(String(100))
    detected_type: Mapped[str | None] = mapped_column(String(20))  # pdf | png | jpeg | <unsupported kind>
    page_count: Mapped[int | None] = mapped_column(Integer)
    has_text_layer: Mapped[bool | None] = mapped_column(Boolean)
    source: Mapped[str] = mapped_column(String(20), default="upload")  # upload | bulk | email | demo
    uploaded_by: Mapped[str | None] = mapped_column(String(60))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    validation_status: Mapped[str] = mapped_column(String(20))  # accepted | rejected
    validation_code: Mapped[str | None] = mapped_column(String(40))
    validation_reason: Mapped[str | None] = mapped_column(Text)
    corrective_action: Mapped[str | None] = mapped_column(Text)
    validation_details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    quality_report: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # If these exact bytes were uploaded before, link to the first upload (evidence for duplicates).
    first_seen_document_id: Mapped[int | None] = mapped_column(ForeignKey("invoice_documents.id"))

    jobs: Mapped[list[ProcessingJob]] = relationship(back_populates="document")


class ProcessingJob(Base):
    __tablename__ = "processing_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)  # uuid4
    document_id: Mapped[int] = mapped_column(ForeignKey("invoice_documents.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued | running | completed | failed | rejected
    current_stage: Mapped[str | None] = mapped_column(String(40))
    stages: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)

    document: Mapped[InvoiceDocument] = relationship(back_populates="jobs")


class ExtractionResult(Base):
    """One row per extraction attempt (native text, OCR raw, OCR enhanced, alt engine, LLM ...)."""

    __tablename__ = "extraction_results"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("invoice_documents.id"), index=True)
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id"), index=True)
    job_id: Mapped[str | None] = mapped_column(String(36), index=True)
    attempt_no: Mapped[int] = mapped_column(Integer)
    method: Mapped[str] = mapped_column(String(40))  # pdf_text | ocr_raw | ocr_enhanced | ocr_alt | llm_vision | structuring
    engine: Mapped[str | None] = mapped_column(String(60))
    preprocessing: Mapped[list[str]] = mapped_column(JSON, default=list)
    text_quality: Mapped[float | None] = mapped_column(Float)
    mean_confidence: Mapped[float | None] = mapped_column(Float)
    raw_text: Mapped[str | None] = mapped_column(Text)
    fields: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    success: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    # LLM provenance (structuring attempts only)
    llm_provider: Mapped[str | None] = mapped_column(String(30))
    llm_model: Mapped[str | None] = mapped_column(String(80))
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    cached: Mapped[bool | None] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
