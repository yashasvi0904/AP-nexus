"""The pipeline stage registry — one source of truth for stage keys, order and labels.

The live run view renders exactly this list; the orchestrator (Phase 2+) executes it.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class StageDef:
    key: str
    label: str
    description: str


PIPELINE: tuple[StageDef, ...] = (
    StageDef("ingest", "Ingestion", "File type, size, integrity, encryption and blank-page checks; original stored and hashed."),
    StageDef("quality", "Document quality", "Text layer, resolution, blur, skew and contrast assessment."),
    StageDef("text_extraction", "Text extraction", "Native PDF text or OCR with enhancement and bounded retries."),
    StageDef("structuring", "Field extraction", "Invoice fields and line items as structured JSON with per-field confidence and evidence."),
    StageDef("completeness", "Completeness gate", "Critical fields present and reliable before any matching."),
    StageDef("vendor", "Vendor verification", "Vendor master lookup by GSTIN and name; status and consistency."),
    StageDef("tax", "GST & HSN/SAC", "Rate lookup, intra/inter-state treatment and independent tax recomputation."),
    StageDef("arithmetic", "Arithmetic", "Line totals, subtotal, discounts, charges and grand total."),
    StageDef("duplicates", "Duplicate detection", "Multi-signal comparison against previously processed invoices."),
    StageDef("po_match", "PO match", "PO identification, line matching, price tolerance and cumulative PO balance."),
    StageDef("grn_match", "GRN match", "Billed vs received quantities across all receipts and invoices."),
    StageDef("exceptions", "Exception memory", "Look up past human resolutions and apply them only within scope."),
    StageDef("decision", "Decision", "Deterministic rules → Approved / Pending / Rejected with grounded explanation."),
)

STAGE_KEYS = tuple(s.key for s in PIPELINE)


def initial_stage_states() -> list[dict]:
    return [{"key": s.key, "label": s.label, "status": "pending", "started_at": None, "finished_at": None,
             "duration_ms": None, "summary": None} for s in PIPELINE]
