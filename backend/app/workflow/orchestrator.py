"""AP Orchestrator — runs the pipeline for one processing job.

Document-level stages (quality → text extraction → structuring) run once per uploaded file;
invoice-level stages (completeness → … → decision) run once per invoice found in it.
Every stage transition is committed immediately (its own short transaction) so the live run view
can stream progress, and is written to the audit trail.

Early stops are explicit:
  * unreadable document     → placeholder invoice in PENDING (a person must obtain a readable copy)
  * not an invoice          → the *upload* is rejected (no invoice, no financial decision)
  * incomplete / unreliable → that invoice goes to PENDING; no matching on guessed data
"""
from __future__ import annotations

import logging
import time
import traceback
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.logging import job_id_var
from app.db.base import utcnow
from app.db.session import SessionLocal
from app.llm.router import get_router
from app.models import ExtractionResult, Invoice, InvoiceCheck, InvoiceDocument, InvoiceItem, ProcessingJob, ReconciliationResult
from app.schemas.extraction import ExtractedInvoice
from app.seed.loader import load_company
from app.services import audit, config_service
from app.rules.financial_rules import check_arithmetic
from app.services.checks import SEVERITY_RANK, CheckResult, findings, persist, stage_status
from app.services.completeness import evaluate as evaluate_completeness
from app.services.duplicate_service import check_duplicates
from app.services.exception_memory import run_for_invoice as run_exception_memory
from app.services.failure_cleanup import release_invoice_effects
from app.services.decision_engine import decide_and_apply
from app.services.facts import InvoiceFacts, from_invoice
from app.services.grn_matching import check_receipts
from app.services.gst_service import validate_tax
from app.services.po_matching import PoMatchResult, match_po
from app.services.vendor_service import VendorResolution, suggest_vendor, verify_vendor
from app.utils.money import format_inr
from app.services.extraction_service import DocumentExtraction, extract_document
from app.services.text_extraction import Attempt, DocumentAssessment, TextExtractionResult, assess_document, extract_text
from app.utils.normalize import normalize_invoice_number
from app.workflow.stages import PIPELINE

log = logging.getLogger("apnexus.workflow")

DOC_STAGES = ("quality", "text_extraction", "structuring")
INVOICE_STAGES = tuple(s.key for s in PIPELINE if s.key not in ("ingest",) + DOC_STAGES)
IMPLEMENTED_INVOICE_STAGES = ("completeness", "vendor", "tax", "arithmetic", "duplicates", "po_match", "grn_match", "exceptions",
                              "decision")
NOT_BUILT = "Not built yet — arrives in a later phase"
SEVERITY = {"failed": 5, "warning": 4, "running": 3, "passed": 2, "skipped": 1, "pending": 0}


@dataclass
class StageOutcome:
    status: str  # passed | warning | failed
    summary: str
    data: dict[str, Any] = field(default_factory=dict)
    stop: str | None = None  # UNREADABLE | NOT_AN_INVOICE | GATE_FAILED


@dataclass
class Ctx:
    job_id: str
    document_id: int
    content: bytes
    kind: str
    settings: Settings
    cfg: dict[str, Any]
    company: dict[str, Any]
    started: float = field(default_factory=time.perf_counter)
    assessment: DocumentAssessment | None = None
    text: TextExtractionResult | None = None
    extraction: DocumentExtraction | None = None
    invoice_ids: list[int] = field(default_factory=list)
    document_sha256: str | None = None
    run_no: int = 1             # evidence run (re-evaluation after a reviewer correction = run 2, 3, …)
    update_job: bool = True     # re-evaluations do not rewrite the original processing job


@dataclass
class InvState:
    facts: InvoiceFacts
    vendor: VendorResolution | None = None
    po: PoMatchResult | None = None
    recon_id: int | None = None
    checks: list[CheckResult] = field(default_factory=list)
    run_no: int = 1


# ---------------------------------------------------------------------------- persistence helpers
def _now_iso() -> str:
    return utcnow().isoformat(timespec="milliseconds")


def _set_stage(stages: list[dict], key: str, **changes) -> list[dict]:
    out = [dict(s) for s in stages]
    for s in out:
        if s["key"] == key:
            s.update(changes)
    return out


def _job_update(job_id: str, fn) -> None:
    with SessionLocal() as db:
        job = db.get(ProcessingJob, job_id)
        fn(db, job)
        db.commit()


def _stage_start(ctx: Ctx, key: str) -> float:
    def fn(db, job):
        job.stages = _set_stage(job.stages, key, status="running", started_at=_now_iso())
        job.current_stage = key
        audit.record(db, "stage_started", f"Stage '{key}' started", document_id=ctx.document_id, job_id=ctx.job_id, stage=key)
    _job_update(ctx.job_id, fn)
    return time.perf_counter()


def _stage_finish(ctx: Ctx, key: str, t0: float, outcome: StageOutcome, invoice_id: int | None = None) -> None:
    ms = int((time.perf_counter() - t0) * 1000)

    def fn(db, job):
        job.stages = _set_stage(job.stages, key, status=outcome.status, finished_at=_now_iso(), duration_ms=ms,
                                summary=outcome.summary)
        audit.record(db, "stage_completed", f"Stage '{key}' {outcome.status}: {outcome.summary}", document_id=ctx.document_id,
                     invoice_id=invoice_id, job_id=ctx.job_id, stage=key,
                     data={"status": outcome.status, "duration_ms": ms, **outcome.data})
    _job_update(ctx.job_id, fn)


def _skip_doc_stages_after(ctx: Ctx, key: str, reason: str) -> None:
    keys = [s.key for s in PIPELINE]
    rest = keys[keys.index(key) + 1:]

    def fn(db, job):
        stages = job.stages
        for k in rest:
            stages = _set_stage(stages, k, status="skipped", summary=reason)
        job.stages = stages
    _job_update(ctx.job_id, fn)


def _invoice_pipeline_initial() -> list[dict]:
    return [{"key": s.key, "label": s.label, "status": "pending", "summary": None, "duration_ms": None}
            for s in PIPELINE if s.key in INVOICE_STAGES]


# ---------------------------------------------------------------------------- document stages
def stage_quality(ctx: Ctx) -> StageOutcome:
    a = assess_document(ctx.content, ctx.kind, min_blur=float(ctx.cfg["quality.min_blur_score"]),
                        min_dpi=int(ctx.cfg["quality.min_dpi"]))
    ctx.assessment = a
    report = {"pages": [q.as_dict() for q in a.quality], "summary": a.summary()}
    with SessionLocal() as db:
        doc = db.get(InvoiceDocument, ctx.document_id)
        doc.quality_report = report
        db.commit()
    grades = {q.grade for q in a.quality}
    status = "warning" if grades & {"poor", "fair"} else "passed"
    return StageOutcome(status, a.summary(), {"pages": report["pages"]})


def stage_text_extraction(ctx: Ctx) -> StageOutcome:
    def persist_attempt(att: Attempt) -> None:
        with SessionLocal() as db:
            db.add(ExtractionResult(
                document_id=ctx.document_id, job_id=ctx.job_id, attempt_no=att.attempt_no, method=att.method, engine=att.engine,
                preprocessing=att.preprocessing, text_quality=att.score, mean_confidence=att.components.get("confidence"),
                raw_text=att.text[:50_000] if att.success else None, success=att.success, error=att.error,
                duration_ms=att.duration_ms, fields={"components": att.components, "detected_regions": att.detected_regions}))
            audit.record(db, "extraction_attempt",
                         f"Attempt {att.attempt_no} ({att.method}): readability {att.score:.2f}"
                         + (f" after {', '.join(att.preprocessing)}" if att.preprocessing else "")
                         + (f" — error: {att.error}" if att.error else ""),
                         document_id=ctx.document_id, job_id=ctx.job_id, stage="text_extraction",
                         data={"method": att.method, "score": att.score, **att.components})
            db.commit()

    threshold = float(ctx.cfg["quality.min_text_quality"])
    res = extract_text(ctx.assessment, threshold=threshold, max_attempts=int(ctx.cfg["ocr.max_attempts"]),
                       on_attempt=persist_attempt)
    ctx.text = res
    n = len(res.attempts)
    data = {"attempts": [{"no": a.attempt_no, "method": a.method, "score": a.score, "ms": a.duration_ms,
                          "preprocessing": a.preprocessing, "error": a.error} for a in res.attempts], "notes": res.notes}
    if res.verdict == "readable":
        b = res.best
        how = "native PDF text" if b.method == "pdf_text" else f"{b.method.replace('_', ' ')} ({b.engine})"
        summary = f"Readable via {how}: readability {b.score:.2f}, text confidence {b.components.get('confidence', 0):.2f}"
        if n > 1:
            summary += f" — best of {n} attempts"
        return StageOutcome("passed" if n == 1 else "warning", summary, data)
    if res.verdict == "no_text_content":
        return StageOutcome("failed", "No readable text — this does not appear to be a document", data, stop="NOT_AN_INVOICE")
    best = f"best readability {res.best.score:.2f}" if res.best else "no text recovered"
    return StageOutcome("failed", f"Unreadable after {n} attempt(s) ({best} < {threshold:.2f})", data, stop="UNREADABLE")


def stage_structuring(ctx: Ctx) -> StageOutcome:
    router = get_router(ctx.settings)
    ex = extract_document(ctx.text.best.pages, router=router, buyer_name=ctx.company["legal_name"],
                          buyer_gstin=ctx.company["gstin"], critical_fields=list(ctx.cfg["extraction.critical_fields"]))
    ctx.extraction = ex
    if ex.not_an_invoice:
        return StageOutcome("failed", f"Document is not an invoice (classified as '{ex.document_type}')", {}, stop="NOT_AN_INVOICE")
    with SessionLocal() as db:
        for idx, inv_ex in enumerate(ex.invoices):
            inv = _create_invoice(db, ctx, inv_ex, first=idx == 0)
            ctx.invoice_ids.append(inv.id)
        db.commit()
    llm = ex.llm
    how = f"{llm['provider']}/{llm['model']}" if llm.get("provider") else "offline rule parser"
    if llm.get("cached"):
        how += " (cached)"
    parts = [f"{len(ex.invoices)} invoice(s) via {how}"]
    if len(ex.invoices) > 1:
        parts.append("pages " + ", ".join(f"{i.page_start}-{i.page_end}" if i.page_end != i.page_start else str(i.page_start) for i in ex.invoices))
    parts.append("confidence " + ", ".join(f"{i.overall_confidence:.2f}" for i in ex.invoices))
    tokens = llm.get("tokens_in", 0) + llm.get("tokens_out", 0)
    if tokens:
        parts.append(f"{tokens:,} tokens")
    warnings = [w for i in ex.invoices for w in i.warnings]
    attempts = [a for i in ex.invoices for a in i.llm_attempts]
    status = "warning" if warnings else "passed"
    return StageOutcome(status, " · ".join(parts), {"llm": llm, "llm_attempts": attempts, "warnings": warnings,
                                                    "invoice_ids": ctx.invoice_ids})


def _d(v: Any) -> Decimal | None:
    return Decimal(str(v)) if v not in (None, "") else None


def _create_invoice(db: Session, ctx: Ctx, ex: ExtractedInvoice, first: bool) -> Invoice:
    # Only reliable values become invoice data. Anything below the confidence floor stays in the
    # extraction record as a flagged suggestion for the reviewer — it is never shown as fact.
    floor = float(ctx.cfg["extraction.field_min_confidence"])

    def v(name: str):
        fv = ex.fields.get(name)
        return fv.value if fv and fv.status == "found" and fv.confidence >= floor else None
    pos = v("place_of_supply")
    inv = Invoice(
        public_id=f"TMP-{ctx.job_id[:8]}-{ex.page_start}", document_id=ctx.document_id, job_id=ctx.job_id,
        page_start=ex.page_start, page_end=ex.page_end,
        vendor_name_extracted=v("vendor_name"), vendor_gstin_extracted=v("vendor_gstin"), buyer_gstin_extracted=v("buyer_gstin"),
        invoice_number=v("invoice_number"), invoice_number_normalized=normalize_invoice_number(v("invoice_number")),
        invoice_date=date.fromisoformat(v("invoice_date")) if v("invoice_date") else None,
        due_date=date.fromisoformat(v("due_date")) if v("due_date") else None,
        po_number=v("po_number"), currency=v("currency"), place_of_supply=pos if pos and len(pos) == 2 else None,
        payment_terms=v("payment_terms"),
        subtotal=_d(v("subtotal")), discount=_d(v("discount")), freight=_d(v("freight")), taxable_value=_d(v("taxable_value")),
        cgst=_d(v("cgst")), sgst=_d(v("sgst")), igst=_d(v("igst")), other_tax=_d(v("other_tax")), round_off=_d(v("round_off")),
        grand_total=_d(v("grand_total")), extraction_confidence=ex.overall_confidence, extraction_method=ex.method,
        document_type=ex.document_type, status="PROCESSING", pipeline=_invoice_pipeline_initial(), decision_codes=[],
    )
    db.add(inv)
    db.flush()
    inv.public_id = f"APN-{utcnow().year}-{inv.id:06d}"
    for ln in ex.line_items:
        db.add(InvoiceItem(invoice_id=inv.id, line_no=ln.line_no, item_code=ln.item_code, description=ln.description,
                           hsn_sac=ln.hsn_sac, quantity=_d(ln.quantity), uom=ln.uom, unit_price=_d(ln.unit_price),
                           discount=_d(ln.discount_amount), discount_pct=_d(ln.discount_pct),
                           discount_per_unit=_d(ln.discount_per_unit),
                           gst_rate=_d(ln.gst_rate), line_total=_d(ln.line_total)))
    llm = ctx.extraction.llm if ctx.extraction else {}
    db.add(ExtractionResult(
        document_id=ctx.document_id, invoice_id=inv.id, job_id=ctx.job_id, attempt_no=len(ctx.text.attempts) + 1,
        method="structuring", engine=ex.method, success=True,
        fields={"fields": {k: fv.model_dump(mode="json") for k, fv in ex.fields.items()},
                "line_items": [li.model_dump(mode="json") for li in ex.line_items], "llm_attempts": ex.llm_attempts,
                "warnings": ex.warnings, "overall_confidence": ex.overall_confidence, "document_type": ex.document_type},
        llm_provider=llm.get("provider"), llm_model=llm.get("model"),
        tokens_in=llm.get("tokens_in") if first else 0, tokens_out=llm.get("tokens_out") if first else 0,
        cached=bool(llm.get("cached")) if llm.get("provider") else None))
    audit.record(db, "invoice_extracted",
                 f"Invoice {inv.public_id} extracted ({ex.method}): {inv.vendor_name_extracted or 'vendor ?'} · "
                 f"{inv.invoice_number or 'no invoice no.'} · total {inv.grand_total if inv.grand_total is not None else '?'}",
                 invoice_id=inv.id, document_id=ctx.document_id, job_id=ctx.job_id, stage="structuring",
                 data={"overall_confidence": ex.overall_confidence, "pages": [ex.page_start, ex.page_end]})
    return inv


# ---------------------------------------------------------------------------- invoice stages
def _invoice_stage(db: Session, inv: Invoice, key: str, outcome: StageOutcome, ms: int) -> None:
    inv.pipeline = _set_stage(inv.pipeline, key, status=outcome.status, summary=outcome.summary, duration_ms=ms)


def _set_status(db: Session, ctx: Ctx, inv: Invoice, status: str, codes: list[str], reason: str, action: str | None) -> None:
    old = inv.status
    inv.status = status
    inv.decision_codes = codes
    inv.status_reason = reason
    inv.recommended_action = action
    inv.decided_at = utcnow()
    inv.decided_by = "system"
    audit.record(db, "status_changed", f"{inv.public_id}: {old} → {status} [{', '.join(codes)}] — {reason}",
                 invoice_id=inv.id, document_id=ctx.document_id, job_id=ctx.job_id,
                 data={"from": old, "to": status, "codes": codes, "recommended_action": action})


def stage_completeness(ctx: Ctx, db: Session, inv: Invoice, ex: ExtractedInvoice) -> StageOutcome:
    gate = evaluate_completeness(ex, critical_fields=list(ctx.cfg["extraction.critical_fields"]),
                                 critical_min=float(ctx.cfg["extraction.critical_field_min_confidence"]),
                                 field_min=float(ctx.cfg["extraction.field_min_confidence"]))
    data = {"issues": [i.__dict__ for i in gate.issues], "warnings": gate.warnings, "codes": gate.codes}
    if gate.passed:
        return StageOutcome("warning" if gate.warnings else "passed", gate.summary(), data)
    code_for = {"missing": "MISSING_CRITICAL_FIELDS", "unreadable": "UNREADABLE_FIELDS", "invalid": "UNREADABLE_FIELDS",
                "ungrounded": "UNREADABLE_FIELDS", "low_confidence": "LOW_CONFIDENCE"}
    persist(db, inv.id, [CheckResult("completeness", f"FIELD_{i.field.upper()}", "fail" if i.problem == "missing" else "uncertain",
                                     i.message, severity="high", finding=code_for[i.problem],
                                     evidence={"field": i.field, "label": i.label, "problem": i.problem,
                                               "confidence": i.confidence}) for i in gate.issues], run_no=ctx.run_no)
    missing = [i.label for i in gate.issues if i.problem == "missing"]
    unreadable = [i.label for i in gate.issues if i.problem in ("unreadable", "invalid", "ungrounded")]
    low = [i.label for i in gate.issues if i.problem == "low_confidence"]
    actions = []
    if missing:
        actions.append(f"Ask the vendor for: {', '.join(missing)} (corrected invoice)")
    if unreadable:
        actions.append(f"Request a clearer copy — unreadable: {', '.join(unreadable)}")
    if low:
        actions.append(f"Verify against the original document: {', '.join(low)}")
    _set_status(db, ctx, inv, "PENDING", gate.codes, gate.summary(), "; ".join(actions))
    return StageOutcome("failed", gate.summary(), data, stop="GATE_FAILED")


def _summarise(checks: list[CheckResult], ok_summary: str) -> str:
    bad = sorted((c for c in checks if c.result != "pass"), key=lambda c: -SEVERITY_RANK.get(c.severity, 0))
    if not bad:
        return ok_summary
    text = "; ".join(c.message for c in bad[:2])
    return text + (f" (+{len(bad) - 2} more)" if len(bad) > 2 else "")


def _record(db: Session, inv: Invoice, st: InvState, checks: list[CheckResult]) -> None:
    persist(db, inv.id, checks, run_no=st.run_no)
    st.checks += checks


def stage_vendor(ctx: Ctx, db: Session, inv: Invoice, ex: ExtractedInvoice, st: InvState) -> StageOutcome:
    checks, res = verify_vendor(db, st.facts, company_gstin=ctx.company["gstin"], registry_mode=str(ctx.cfg["gst.registry_mode"]),
                                data_dir=ctx.settings.data_dir, name_min=float(ctx.cfg["vendor.name_min_similarity"]))
    st.vendor = res
    inv.vendor_id = res.vendor.id if res.vendor else None
    _record(db, inv, st, checks)
    v = res.vendor
    reg = next((c for c in checks if c.code == "GST_REGISTRATION_STATUS" and c.ok), None)
    ok = (f"{v.vendor_code} {v.legal_name} · {v.status} · GSTIN valid"
          + (" · registration Active (simulated registry)" if reg else "")) if v else ""
    return StageOutcome(stage_status(checks), _summarise(checks, ok), {"findings": findings(checks), "vendor_id": inv.vendor_id})


def stage_tax(ctx: Ctx, db: Session, inv: Invoice, ex: ExtractedInvoice, st: InvState) -> StageOutcome:
    checks, info = validate_tax(db, st.facts, st.vendor.vendor if st.vendor else None, company_state=ctx.company["state_code"],
                                tax_tol=Decimal(str(ctx.cfg["tolerance.tax_rounding_abs"])))
    _record(db, inv, st, checks)
    ok = next((c.message for c in checks if c.code == "TAX_AMOUNT"), "Tax checks passed")
    return StageOutcome(stage_status(checks), _summarise(checks, ok), {"findings": findings(checks), "supply": info.get("mode")})


def stage_arithmetic(ctx: Ctx, db: Session, inv: Invoice, ex: ExtractedInvoice, st: InvState) -> StageOutcome:
    checks = check_arithmetic(st.facts, Decimal(str(ctx.cfg["tolerance.rounding_abs"])))
    _record(db, inv, st, checks)
    ok = f"{len(st.facts.lines)} line(s), taxable value and grand total {format_inr(st.facts.grand_total)} all add up"
    return StageOutcome(stage_status(checks), _summarise(checks, ok), {"findings": findings(checks)})


def stage_duplicates(ctx: Ctx, db: Session, inv: Invoice, ex: ExtractedInvoice, st: InvState) -> StageOutcome:
    checks, verdict = check_duplicates(db, inv, lookback_days=int(ctx.cfg["duplicate.lookback_days"]),
                                       threshold=float(ctx.cfg["duplicate.probable_threshold"]))
    _record(db, inv, st, checks)
    data = {"findings": findings(checks), "classification": verdict.classification,
            "matched_invoice_id": verdict.match.id if verdict.match else None, "signals": verdict.signals}
    if verdict.classification == "confirmed":
        m = verdict.match
        _set_status(db, ctx, inv, "REJECTED", ["DUPLICATE_CONFIRMED"], checks[0].message,
                    f"No payment: {m.public_id} is the payable record for this invoice. "
                    "Inform the vendor only if they resent it by mistake.")
        return StageOutcome("failed", checks[0].message, data, stop="DUPLICATE")
    return StageOutcome(stage_status(checks), checks[0].message, data)


def _recon_status(checks: list[CheckResult], res: PoMatchResult | None) -> str:
    if res is None or res.po is None:
        return "unmatched"
    if any(c.finding == "BUNDLE_MAPPING_AMBIGUOUS" for c in checks):
        return "ambiguous"
    if any(c.result in ("fail", "warn", "uncertain") for c in checks):
        return "discrepancy"
    return "matched"


def stage_po_match(ctx: Ctx, db: Session, inv: Invoice, ex: ExtractedInvoice, st: InvState) -> StageOutcome:
    cfg = ctx.cfg
    # Policy: a probable duplicate holds no PO balance while unresolved — evaluate, don't reserve.
    probable_dup = "DUPLICATE_PROBABLE" in findings(st.checks)
    checks, res = match_po(db, inv, inv.vendor_id, router=get_router(ctx.settings),
                           price_tol=Decimal(str(cfg["tolerance.price_pct"])), qty_tol=Decimal(str(cfg["tolerance.quantity_pct"])),
                           rounding=Decimal(str(cfg["tolerance.rounding_abs"])), min_score=float(cfg["po.line_match_min_score"]),
                           allow_implied=bool(cfg["po.allow_implied_po"]), review_bundles=bool(cfg["approval.require_review_for_bundles"]),
                           reserve_balance=not probable_dup,
                           defer_reason="probable duplicate pending review — a reviewer must confirm it is not a duplicate first")
    st.po = res
    _record(db, inv, st, checks)
    a = res.allocation
    summary_ok = ""
    if res.po is not None:
        matched = sum(1 for lc in res.lines if lc.match in ("matched", "bundled"))
        summary_ok = (f"{res.po.po_number} ({res.identification}) · {matched}/{len(res.lines)} line(s) matched"
                      + (" (bundle verified)" if res.match_type == "bundled" else "")
                      + (f" · PO used {format_inr(a.po_value - a.remaining_after)} of {format_inr(a.po_value)}, "
                         f"balance {format_inr(a.remaining_after)} · reserved" if a and a.reserved else ""))
    rec = ReconciliationResult(
        invoice_id=inv.id, po_id=res.po.id if res.po else None, po_identification=res.identification, match_type=res.match_type,
        status=_recon_status(checks, res), po_value=a.po_value if a else (res.po.taxable_total if res.po else None),
        previously_allocated=a.prior.value_at_po_price if a else None, this_invoice_amount=a.this_value_at_po_price if a else None,
        remaining_after=a.remaining_after if a else None, line_comparisons=[lc.as_dict() for lc in res.lines],
        mapping_confidence=res.mapping_confidence, summary=_summarise(checks, summary_ok))
    db.add(rec)
    db.flush()
    st.recon_id = rec.id
    data = {"findings": findings(checks), "po_id": rec.po_id, "reserved": bool(a and a.reserved),
            "remaining_after": str(a.remaining_after) if a else None}
    return StageOutcome(stage_status(checks), _summarise(checks, summary_ok), data)


def stage_grn_match(ctx: Ctx, db: Session, inv: Invoice, ex: ExtractedInvoice, st: InvState) -> StageOutcome:
    res = st.po
    if res is None or res.po is None or not res.billed_qty_by_item:
        return StageOutcome("skipped", "Not checked: no reliably matched PO lines to compare with receipts")
    checks, info = check_receipts(db, res.po, inv.id, res.billed_qty_by_item, qty_tol=Decimal(str(ctx.cfg["tolerance.quantity_pct"])),
                                  bill_only_received=bool(ctx.cfg["po.bill_only_received"]))
    _record(db, inv, st, checks)
    if st.recon_id is not None:
        rec = db.get(ReconciliationResult, st.recon_id)
        rec.grn_ids = info["grn_ids"]
        if any(c.result != "pass" for c in checks) and rec.status == "matched":
            rec.status = "discrepancy"
        lines = []
        for lc in rec.line_comparisons:
            lc = dict(lc)
            lc["received_by_item"] = {k: info["accepted_by_item"].get(k, "0") for k in (lc.get("billed_qty_by_item") or {})}
            lines.append(lc)
        rec.line_comparisons = lines
    ok = f"Billed ≤ received on every line ({', '.join(info['grn_numbers'])})"
    if res.po and any(g for g in info["grn_numbers"]) and len(info["grn_numbers"]) > 1:
        ok += " — partial deliveries combined"
    return StageOutcome(stage_status(checks), _summarise(checks, ok), {"findings": findings(checks), "grns": info["grn_numbers"]})


def stage_exceptions(ctx: Ctx, db: Session, inv: Invoice, ex: ExtractedInvoice, st: InvState) -> StageOutcome:
    cfg = ctx.cfg
    if not bool(cfg["memory.enabled"]):
        return StageOutcome("skipped", "Exception memory is switched off in settings")
    new_checks, verdicts = run_exception_memory(db, inv, st.checks, eligible_types=list(cfg["memory.eligible_exception_types"]),
                                                auto_apply=bool(cfg["memory.auto_apply"]))
    if not verdicts:
        open_codes = sorted(set(findings(st.checks)))
        if open_codes:
            return StageOutcome("passed", f"Not applicable: the open finding(s) {', '.join(open_codes)} are not memory-eligible "
                                "(hard controls are never resolved by past approvals) — they need human review", {"applied": []})
        return StageOutcome("passed", "No open discrepancy to look up", {"applied": []})
    _record(db, inv, st, new_checks)
    applied = [v for v in verdicts if v.applied]
    summary = "; ".join(c.message for c in new_checks)
    status = "passed" if len(applied) == len(verdicts) else "warning"
    return StageOutcome(status, summary, {"applied": [v.chosen.id for v in applied],
                                          "unresolved": [v.finding for v in verdicts if not v.applied]})


def stage_decision(ctx: Ctx, db: Session, inv: Invoice, ex: ExtractedInvoice, st: InvState) -> StageOutcome:
    d = decide_and_apply(db, inv, ctx.cfg, actor="system")
    status = {"APPROVED": "passed", "PENDING": "warning", "REJECTED": "failed"}[d.status]
    first = d.reason.split("\n")[0]
    tail = (f" — {', '.join(d.codes)}" if d.codes else "")
    return StageOutcome(status, f"{first}{tail}", {"status": d.status, "codes": d.codes, "action": d.action})


INVOICE_STAGE_FNS = {"vendor": stage_vendor, "tax": stage_tax, "arithmetic": stage_arithmetic, "duplicates": stage_duplicates,
                     "po_match": stage_po_match, "grn_match": stage_grn_match, "exceptions": stage_exceptions,
                     "decision": stage_decision}


# ---------------------------------------------------------------------------- early stops
def _finalise_unreadable(ctx: Ctx) -> None:
    q = ctx.assessment.summary() if ctx.assessment else "unknown quality"
    attempts = ", ".join(f"{a.method} {a.score:.2f}" for a in ctx.text.attempts) if ctx.text else "none"
    with SessionLocal() as db:
        inv = Invoice(public_id=f"TMP-{ctx.job_id[:8]}", document_id=ctx.document_id, job_id=ctx.job_id, status="PROCESSING",
                      pipeline=[dict(s, status="skipped", summary="Document unreadable — no data to check") for s in _invoice_pipeline_initial()],
                      decision_codes=[], extraction_method="none", extraction_confidence=0.0)
        db.add(inv)
        db.flush()
        inv.public_id = f"APN-{utcnow().year}-{inv.id:06d}"
        reason = (f"Document could not be read reliably ({q}). Recovery attempts: {attempts}. "
                  "No fields were extracted and no matching was attempted — nothing was guessed.")
        _set_status(db, ctx, inv, "PENDING", ["UNREADABLE_DOCUMENT"], reason,
                    "Request a clear, legible copy of the invoice (original PDF preferred) from the vendor.")
        db.flush()
        decide_and_apply(db, inv, ctx.cfg, actor="system")
        inv.status_reason = reason  # keep the specific recovery history as the headline
        inv.pipeline = _set_stage(inv.pipeline, "decision", status="warning", summary="PENDING — UNREADABLE_DOCUMENT")
        ctx.invoice_ids.append(inv.id)
        db.commit()


def _finalise_not_invoice(ctx: Ctx, why: str) -> None:
    with SessionLocal() as db:
        doc = db.get(InvoiceDocument, ctx.document_id)
        doc.validation_status = "rejected"
        doc.validation_code = "NOT_AN_INVOICE"
        doc.validation_reason = why
        doc.corrective_action = "This file does not contain an invoice. Ask the vendor to send the invoice itself (PDF preferred)."
        audit.record(db, "document_rejected", f"Document rejected [NOT_AN_INVOICE]: {why}", document_id=ctx.document_id,
                     job_id=ctx.job_id, stage="structuring")
        db.commit()


# ---------------------------------------------------------------------------- job runner entry
def _claim(job_id: str) -> bool:
    with SessionLocal() as db:
        res = db.execute(update(ProcessingJob).where(ProcessingJob.id == job_id, ProcessingJob.status == "queued")
                         .values(status="running", started_at=utcnow()))
        db.commit()
        return res.rowcount == 1


def run_job(job_id: str) -> None:
    """Process one queued job end-to-end. Safe to call twice: only one caller can claim the job."""
    if not _claim(job_id):
        log.info("job %s not claimable (already running or finished)", job_id)
        return
    token = job_id_var.set(job_id)
    settings = get_settings()
    try:
        with SessionLocal() as db:
            job = db.get(ProcessingJob, job_id)
            doc = db.get(InvoiceDocument, job.document_id)
            content = (settings.storage_dir / Path(doc.storage_path)).read_bytes()
            ctx = Ctx(job_id=job_id, document_id=doc.id, content=content, kind=doc.detected_type, settings=settings,
                      cfg=config_service.snapshot(db), company=load_company(settings.data_dir), document_sha256=doc.sha256)
            audit.record(db, "job_started", f"Processing started for '{doc.original_filename}'", document_id=doc.id, job_id=job_id)
            db.commit()
        _run(ctx)
    except Exception as exc:
        log.exception("job failed")
        err = f"{type(exc).__name__}: {exc}"

        failed_ids: list[int] = []

        def fn(db, job):
            job.status = "failed"
            job.error = err
            job.finished_at = utcnow()
            if job.current_stage:
                job.stages = _set_stage(job.stages, job.current_stage, status="failed", summary=f"Internal error: {err[:200]}")
            audit.record(db, "job_failed", f"Processing failed: {err}", document_id=job.document_id, job_id=job_id,
                         data={"traceback": traceback.format_exc()[-2000:]})
            for inv in db.scalars(select(Invoice).where(Invoice.job_id == job_id, Invoice.status == "PROCESSING")):
                failed_ids.append(inv.id)  # only invoices this failure leaves incomplete — never completed ones
                inv.status, inv.decision_codes = "PENDING", ["PROCESSING_ERROR"]
                inv.status_reason = f"Automatic processing failed ({err[:150]}); manual review required."
        _job_update(job_id, fn)
        release_invoice_effects(failed_ids, reason=f"job failed: {err[:150]}")
        _open_error_reviews(failed_ids)
    finally:
        job_id_var.reset(token)


def _run_inline(ctx: Ctx) -> None:
    """Run the same document stages without importing the heavier LangGraph runtime."""
    stage_fns = {"quality": stage_quality, "text_extraction": stage_text_extraction, "structuring": stage_structuring}
    for key in DOC_STAGES:
        t0 = _stage_start(ctx, key)
        outcome = stage_fns[key](ctx)
        _stage_finish(ctx, key, t0, outcome)
        if outcome.stop == "UNREADABLE":
            _skip_doc_stages_after(ctx, key, "Document unreadable — stopped before extracting or matching anything")
            _finalise_unreadable(ctx)
            _sync_job_invoice_stages(ctx)
            _complete(ctx, "completed")
            return
        if outcome.stop == "NOT_AN_INVOICE":
            _skip_doc_stages_after(ctx, key, "Not an invoice — upload rejected")
            _finalise_not_invoice(ctx, outcome.summary)
            _complete(ctx, "rejected")
            return
    _process_all_invoices(ctx)


def _run(ctx: Ctx) -> None:
    """Execute the document pipeline using the deployment's configured workflow engine."""
    if ctx.settings.workflow_engine == "inline":
        _run_inline(ctx)
        return
    from app.workflow.graph import document_graph

    document_graph().invoke({"ctx": ctx, "stopped_at": None, "stop": None, "summary": None})


def describe_inline_workflow() -> dict[str, Any]:
    def graph_data(nodes: list[str], edges: list[dict[str, Any]]) -> dict[str, Any]:
        mermaid = "\n".join(["flowchart TD", *(f"  {e['source']} --> {e['target']}" for e in edges)])
        return {"nodes": nodes, "edges": edges, "mermaid": mermaid}

    document_nodes = [*DOC_STAGES, "unreadable", "not_invoice", "invoices"]
    document_edges: list[dict[str, Any]] = []
    for index, key in enumerate(DOC_STAGES):
        target = DOC_STAGES[index + 1] if index + 1 < len(DOC_STAGES) else "invoices"
        document_edges.extend([
            {"source": key, "target": target, "conditional": True},
            {"source": key, "target": "unreadable", "conditional": True},
            {"source": key, "target": "not_invoice", "conditional": True},
        ])
    document_edges.extend({"source": key, "target": "__end__", "conditional": False}
                          for key in ("unreadable", "not_invoice", "invoices"))

    invoice_nodes = [*INVOICE_STAGES, "finalise_stopped"]
    invoice_edges: list[dict[str, Any]] = []
    for index, key in enumerate(INVOICE_STAGES):
        target = INVOICE_STAGES[index + 1] if index + 1 < len(INVOICE_STAGES) else "__end__"
        invoice_edges.extend([
            {"source": key, "target": target, "conditional": True},
            {"source": key, "target": "finalise_stopped", "conditional": True},
        ])
    invoice_edges.append({"source": "finalise_stopped", "target": "__end__", "conditional": False})
    return {
        "engine": "Inline stage runner",
        "version": "low-memory",
        "document": graph_data(document_nodes, document_edges),
        "invoice": graph_data(invoice_nodes, invoice_edges),
    }


def _process_all_invoices(ctx: Ctx) -> None:
    """Invoice-level stages, per invoice. Each invoice's own `pipeline` is the source of truth and is
    committed at every transition; the job-level view is re-aggregated from it after each one, so a
    multi-invoice PDF shows per-invoice progress live. A crash on one invoice is contained to it."""
    errors: list[str] = []
    for n, (inv_id, ex) in enumerate(zip(ctx.invoice_ids, ctx.extraction.invoices), start=1):
        try:
            _process_invoice(ctx, inv_id, ex)
        except Exception as exc:  # isolate: this invoice → PENDING/PROCESSING_ERROR, the others continue
            log.exception("invoice %s failed", inv_id)
            errors.append(f"invoice {n}: {type(exc).__name__}: {exc}")
            _invoice_failed(ctx, inv_id, exc)
        _sync_job_invoice_stages(ctx)
    if errors:
        _job_update(ctx.job_id, lambda db, job: setattr(job, "error", "; ".join(errors)[:2000]))
    _complete(ctx, "completed_with_errors" if errors else "completed")


def _process_invoice(ctx: Ctx, inv_id: int, ex: ExtractedInvoice) -> None:
    """Run one invoice using the configured graph or memory-limited sequential runner."""
    with SessionLocal() as db:
        inv = db.get(Invoice, inv_id)
        fields = {k: fv.model_dump(mode="json") for k, fv in ex.fields.items()}
        st = InvState(facts=from_invoice(inv, fields, ctx.document_sha256), run_no=ctx.run_no)
        stopped_at = None
        if ctx.settings.workflow_engine == "inline":
            route = []
            for key in INVOICE_STAGES:
                outcome, hint = _run_invoice_stage(ctx, db, inv, ex, st, key)
                route.append(key)
                if outcome.stop:
                    stopped_at = key
                    _finalise_stopped(ctx, db, inv, key, hint)
                    route.append("finalise_stopped")
                    break
            engine_name = "Inline runner"
        else:
            from app.workflow.graph import invoice_graph

            final = invoice_graph().invoke({"ctx": ctx, "db": db, "inv": inv, "ex": ex, "st": st, "stopped": None, "hint": None,
                                            "route": []})
            route = final.get("route", [])
            stopped_at = final.get("stopped")
            engine_name = "LangGraph"
        audit.record(db, "graph_route", f"{inv.public_id} · {engine_name} route: {' → '.join(route)}", invoice_id=inv.id,
                     document_id=ctx.document_id, job_id=ctx.job_id, data={"route": route, "stopped_at": stopped_at})
        db.commit()


def _run_invoice_stage(ctx: Ctx, db: Session, inv: Invoice, ex: ExtractedInvoice, st: InvState, key: str) -> tuple[StageOutcome, dict | None]:
    """One invoice-graph node: run the stage, record it, commit, refresh the live job view."""
    if key not in IMPLEMENTED_INVOICE_STAGES:
        outcome = StageOutcome("skipped", NOT_BUILT)
        _invoice_stage(db, inv, key, outcome, 0)
        return outcome, None
    inv.pipeline = _set_stage(inv.pipeline, key, status="running", started_at=_now_iso())
    audit.record(db, "stage_started", f"{inv.public_id} · stage '{key}' started", invoice_id=inv.id,
                 document_id=ctx.document_id, job_id=ctx.job_id, stage=key)
    db.commit()  # commit before syncing: SQLite allows one writer at a time
    _sync_job_invoice_stages(ctx, running=key)
    t0 = time.perf_counter()
    outcome = (stage_completeness(ctx, db, inv, ex) if key == "completeness"
               else INVOICE_STAGE_FNS[key](ctx, db, inv, ex, st))
    ms = int((time.perf_counter() - t0) * 1000)
    _invoice_stage(db, inv, key, outcome, ms)
    audit.record(db, "stage_completed", f"{inv.public_id} · stage '{key}' {outcome.status}: {outcome.summary}",
                 invoice_id=inv.id, document_id=ctx.document_id, job_id=ctx.job_id, stage=key,
                 data={"status": outcome.status, "duration_ms": ms, **outcome.data})
    hint = _vendor_hint(db, inv, ex) if outcome.stop == "GATE_FAILED" else None
    db.commit()
    _sync_job_invoice_stages(ctx)
    return outcome, hint


def _finalise_stopped(ctx: Ctx, db: Session, inv: Invoice, stopped: str, hint: dict | None) -> None:
    """The invoice stopped early (incomplete, probable/confirmed duplicate …): the remaining stages are marked
    skipped, and the decision engine still finalises it — review task, vendor draft, decision report —
    without inventing checks."""
    for key in INVOICE_STAGES[INVOICE_STAGES.index(stopped) + 1:]:
        summary = "Stopped earlier for this invoice"
        if key == "vendor" and hint:
            summary = (f"Not verified (stopped at {stopped}). Unverified suggestion for the reviewer: "
                       f"{hint['vendor_code']} {hint['legal_name']} — {hint['basis']}")
        _invoice_stage(db, inv, key, StageOutcome("skipped", summary), 0)
    d = decide_and_apply(db, inv, ctx.cfg, actor="system")
    inv.pipeline = _set_stage(inv.pipeline, "decision", status={"APPROVED": "passed", "PENDING": "warning",
                                                                 "REJECTED": "failed"}[d.status],
                              summary=f"{d.status} (stopped at {stopped})" + (f" — {', '.join(d.codes)}" if d.codes else ""))
    db.commit()
    _sync_job_invoice_stages(ctx)


def _vendor_hint(db: Session, inv: Invoice, ex: ExtractedInvoice) -> dict | None:
    """Fix #3: when an invoice stops before vendor verification (e.g. GSTIN read with low confidence),
    record a probable vendor as an UNVERIFIED suggestion. inv.vendor_id is deliberately left unset,
    no check passes because of it, and the invoice stays PENDING."""
    g = ex.fields.get("vendor_gstin")
    nm = ex.fields.get("vendor_name")
    gstin = g.value if g is not None and g.status == "found" else None  # never from ungrounded/unreadable values
    name = nm.value if nm is not None and nm.status == "found" else None
    if not gstin and not name:
        return None
    hint = suggest_vendor(db, printed_gstin=gstin, gstin_confidence=g.confidence if gstin else None,
                          gstin_evidence=g.evidence if gstin else None, vendor_name=name,
                          name_confidence=nm.confidence if name else None)
    if hint is None:
        return None
    db.add(InvoiceCheck(invoice_id=inv.id, stage="vendor", check_code="VENDOR_SUGGESTION", finding_code=None,
                        result="uncertain", severity="info",
                        message=f"Unverified suggestion: {hint['vendor_code']} {hint['legal_name']}. {hint['basis']}. "
                                "Not used for verification — confirm the GSTIN against the original document.",
                        evidence=hint))
    inv.recommended_action = ((inv.recommended_action + "; ") if inv.recommended_action else "") + (
        f"Probable vendor (unverified): {hint['vendor_code']} {hint['legal_name']} — confirm the GSTIN against the original")
    audit.record(db, "vendor_suggested", f"{inv.public_id}: unverified vendor suggestion {hint['vendor_code']} ({hint['method']})",
                 invoice_id=inv.id, document_id=inv.document_id, job_id=inv.job_id, stage="vendor", data=hint)
    return hint


def _invoice_failed(ctx: Ctx, inv_id: int, exc: Exception) -> None:
    """Contain an unexpected error to one invoice: mark its running stage failed, the rest skipped, PENDING.
    Side effects committed earlier in the attempt (PO reservation, exception-memory uses) are released first."""
    err = f"{type(exc).__name__}: {exc}"
    release_invoice_effects([inv_id], reason=f"invoice processing failed: {err[:150]}")
    with SessionLocal() as db:
        inv = db.get(Invoice, inv_id)
        pipeline = [dict(s) for s in inv.pipeline]
        failed_at = next((s["key"] for s in pipeline if s["status"] == "running"), None)
        for s in pipeline:
            if s["key"] == failed_at:
                s.update(status="failed", summary=f"Internal error: {err[:200]}")
            elif s["status"] in ("pending", "running"):
                s.update(status="skipped", summary="Not run: processing error on this invoice")
        inv.pipeline = pipeline
        if inv.status == "PROCESSING":
            inv.status, inv.decision_codes = "PENDING", ["PROCESSING_ERROR"]
            inv.status_reason = f"Automatic processing failed at stage '{failed_at}' ({err[:150]}); manual review required."
            inv.recommended_action = "Re-process the document, or review the invoice manually."
            inv.decided_by, inv.decided_at = "system", utcnow()
        audit.record(db, "invoice_processing_error", f"{inv.public_id}: processing error at stage '{failed_at}': {err}",
                     invoice_id=inv.id, document_id=ctx.document_id, job_id=ctx.job_id, stage=failed_at,
                     data={"traceback": traceback.format_exc()[-2000:]})
        db.commit()
    _open_error_reviews([inv_id], ctx.cfg)


def _open_error_reviews(invoice_ids: list[int], cfg: dict | None = None) -> None:
    """Make a processing-error invoice reviewable: review task + decision report via the decision engine.
    Runs after the PENDING/PROCESSING_ERROR status is committed, so a second failure here cannot lose it."""
    for inv_id in invoice_ids:
        try:
            with SessionLocal() as db:
                inv = db.get(Invoice, inv_id)
                if inv is None or inv.status != "PENDING" or "PROCESSING_ERROR" not in (inv.decision_codes or []):
                    continue
                d = decide_and_apply(db, inv, cfg or config_service.snapshot(db), actor="system")
                inv.pipeline = _set_stage(inv.pipeline, "decision", status="warning",
                                          summary=f"{d.status} — {', '.join(d.codes)}")
                db.commit()
        except Exception:  # the status is already safe (PENDING); the task can be rebuilt by a re-decision
            log.exception("could not open a review task for invoice %s", inv_id)


def _sync_job_invoice_stages(ctx: Ctx, running: str | None = None) -> None:
    """Re-aggregate every invoice's live pipeline onto the job (what the live run view reads)."""
    if not ctx.update_job:
        return
    with SessionLocal() as db:
        job = db.get(ProcessingJob, ctx.job_id)
        invs = [db.get(Invoice, i) for i in ctx.invoice_ids]
        multi = len(invs) > 1
        stages = job.stages
        for key in INVOICE_STAGES:
            entries = [next((x for x in inv.pipeline if x["key"] == key), {"status": "pending"}) for inv in invs]
            statuses = [e["status"] for e in entries]
            if all(st == "pending" for st in statuses):
                continue
            if "running" in statuses or "pending" in statuses:
                agg = "running"
            else:
                agg = max(statuses, key=lambda st: SEVERITY.get(st, 0))
            if multi:
                summary = " | ".join(f"Invoice {n}: {e.get('summary') or e['status']}" for n, e in enumerate(entries, 1))
            else:
                summary = entries[0].get("summary")
            extra = {"finished_at": _now_iso()} if agg not in ("running",) else {}
            stages = _set_stage(stages, key, status=agg, summary=summary, **extra)
        job.stages = stages
        job.current_stage = running if running else job.current_stage
        db.commit()


def _complete(ctx: Ctx, status: str) -> None:
    ms = int((time.perf_counter() - ctx.started) * 1000)

    def fn(db, job):
        job.status = status
        job.finished_at = utcnow()
        job.current_stage = None
        for inv_id in ctx.invoice_ids:
            inv = db.get(Invoice, inv_id)
            if inv is not None:
                inv.processing_ms = ms
        audit.record(db, "job_completed", f"Processing {status} in {ms / 1000:.1f}s ({len(ctx.invoice_ids)} invoice record(s))",
                     document_id=ctx.document_id, job_id=ctx.job_id, data={"duration_ms": ms, "invoice_ids": ctx.invoice_ids})
    _job_update(ctx.job_id, fn)


# ---------------------------------------------------------------------------- re-evaluation (reviewer corrections)
class ReevaluationError(RuntimeError):
    pass


def reevaluate_invoice(invoice_id: int, *, actor: str, reason: str, corrections: dict | None = None) -> None:
    """Re-run the invoice-level stages (completeness → decision) as a new evidence run.

    Used after a reviewer corrects fields. The stored extraction is reused (the document is not read
    again); corrections are applied as a new extraction record (the old one is kept). The previous
    run's PO reservation and exception-memory uses are released first and re-claimed by the new run.
    The original processing job is not rewritten."""
    from app.schemas.extraction import FieldValue, LineItem
    from app.services.decision_engine import latest_run

    settings = get_settings()
    with SessionLocal() as db:
        inv = db.get(Invoice, invoice_id)
        doc = db.get(InvoiceDocument, inv.document_id)
        rec = db.scalar(select(ExtractionResult).where(ExtractionResult.invoice_id == invoice_id,
                                                       ExtractionResult.method == "structuring").order_by(ExtractionResult.id.desc()))
        if rec is None:
            raise ReevaluationError("No extraction to re-evaluate (unreadable document)")
        data = rec.fields or {}
        ex = ExtractedInvoice(page_start=inv.page_start, page_end=inv.page_end, document_type=data.get("document_type") or "invoice",
                              fields={k: FieldValue(**v) for k, v in (data.get("fields") or {}).items()},
                              line_items=[LineItem(**li) for li in data.get("line_items") or []], method=rec.engine or "stored",
                              overall_confidence=data.get("overall_confidence") or 0.0, warnings=data.get("warnings") or [])
        if corrections:
            ex.fields.update(corrections)
            db.add(ExtractionResult(document_id=inv.document_id, invoice_id=inv.id, job_id=inv.job_id, attempt_no=rec.attempt_no + 1,
                                    method="structuring", engine=f"reviewer:{actor}", success=True,
                                    fields={**data, "fields": {k: fv.model_dump(mode="json") for k, fv in ex.fields.items()},
                                            "corrected_by": actor, "correction_reason": reason}))
        run = latest_run(db, inv.id) + 1
        cfg = config_service.snapshot(db)
        inv.status, inv.decision_codes, inv.duplicate_of_id = "PROCESSING", [], None
        inv.pipeline = _invoice_pipeline_initial()
        audit.record(db, "reevaluation_started", f"{inv.public_id}: re-evaluation (run {run}) by {actor} — {reason}",
                     invoice_id=inv.id, document_id=inv.document_id, actor=actor, data={"run_no": run})
        db.commit()
        ctx = Ctx(job_id=inv.job_id, document_id=inv.document_id, content=b"", kind=doc.detected_type or "pdf", settings=settings,
                  cfg=cfg, company=load_company(settings.data_dir), invoice_ids=[invoice_id], document_sha256=doc.sha256,
                  run_no=run, update_job=False)
    release_invoice_effects([invoice_id], reason=f"re-evaluation: {reason}", actor=actor)
    try:
        _process_invoice(ctx, invoice_id, ex)
    except Exception as exc:  # contained exactly like a pipeline failure
        log.exception("re-evaluation failed")
        _invoice_failed(ctx, invoice_id, exc)
