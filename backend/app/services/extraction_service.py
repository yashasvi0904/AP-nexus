"""Stage 4 — structured extraction with grounding and field-level confidence.

For each invoice found in the document:
  1. The offline parser always runs (cheap, deterministic).
  2. If an LLM is configured, it extracts too (primary source); if every provider fails we fall
     back to the parser and say so.
  3. Every value is GROUNDED: its evidence must exist in the document text and must contain the
     value. A model value that isn't printed in the document is discarded — never used.
  4. Confidence per field = min(text confidence where it was read, format validity, method/agreement).
     Values are treated as uncalibrated; the thresholds that act on them are configuration.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from app.llm.prompts import EXTRACTION_SCHEMA, EXTRACTION_VERSION, extraction_system_prompt, extraction_user_prompt, validate_extraction
from app.llm.router import AllProvidersFailed, LlmResult, LlmRouter
from app.schemas.extraction import AMOUNT_FIELDS, DATE_FIELDS, HEADER_FIELDS, ExtractedInvoice, FieldValue, LineItem
from app.services.invoice_parser import LABELS, Candidate, OfflineParser, ParseResult, label_present
from app.services.text_layout import PageText, TextItem
from app.utils.gstin import normalize_gstin, validate_gstin
from app.utils.discounts import effective_unit_price, parse_discount
from app.utils.money import to_decimal
from app.utils.normalize import normalize_invoice_number, normalize_po_number
from app.utils.parsing import AMOUNT_PATTERN, DATE_PATTERN, parse_date, squash, state_code_from_text

log = logging.getLogger("apnexus.extraction")

NON_INVOICE_TYPES = {"quotation", "purchase_order", "receipt", "delivery_challan", "other"}


@dataclass
class DocumentExtraction:
    invoices: list[ExtractedInvoice]
    llm: dict[str, Any] = field(default_factory=dict)  # provider/model/tokens/cached/attempts (aggregated)
    not_an_invoice: bool = False
    document_type: str | None = None
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------- boundaries
def detect_boundaries(pages: list[PageText], buyer_gstin: str | None) -> list[list[PageText]]:
    """Split a multi-page PDF into invoices: a page starts a new invoice when it carries an invoice
    number different from the current group's. Pages without one (continuations) join the previous."""
    if len(pages) <= 1:
        return [pages]
    groups: list[list[PageText]] = []
    current: list[PageText] = []
    current_no: str | None = None
    for page in pages:
        cand = OfflineParser([page], buyer_gstin).parse().fields.get("invoice_number")
        number = normalize_invoice_number(cand.raw) if cand else None
        if current and number and current_no and number != current_no:
            groups.append(current)
            current, current_no = [], None
        current.append(page)
        current_no = current_no or number
    groups.append(current)
    return groups


# ---------------------------------------------------------------------------- normalisation & validation
def _normalise(name: str, raw: str) -> tuple[Any, float, list[str], str]:
    """Return (typed value, validator score 0-1, notes, status)."""
    notes: list[str] = []
    raw = raw.strip()
    if name in AMOUNT_FIELDS:
        d = to_decimal(raw)
        if d is None:
            return None, 0.0, [f"'{raw}' is not a valid amount"], "invalid"
        return str(d), 1.0, notes, "found"
    if name in DATE_FIELDS:
        d = parse_date(raw) or (parse_date(DATE_PATTERN.search(raw).group(1)) if DATE_PATTERN.search(raw) else None)
        if d is None:
            return None, 0.0, [f"'{raw}' is not a valid date"], "invalid"
        plausible = date(2015, 1, 1) <= d <= date(date.today().year + 1, 12, 31)
        if not plausible:
            notes.append("Date is outside the plausible range")
        return d.isoformat(), 1.0 if plausible else 0.5, notes, "found"
    if name in ("vendor_gstin", "buyer_gstin"):
        g = normalize_gstin(raw)
        v = validate_gstin(g)
        if not v.is_valid:
            notes.append("GSTIN fails structural/check-digit validation: " + "; ".join(v.errors) + " (possible misread)")
            return g, 0.45, notes, "found"
        return g, 1.0, notes, "found"
    if name == "po_number":
        po = normalize_po_number(raw)
        score = 1.0 if po and re.fullmatch(r"PO-\d{4}-\d{4,5}", po) else 0.8
        return po, score, notes, "found"
    if name == "invoice_number":
        ok = 2 <= len(raw) <= 40 and bool(re.search(r"\d", raw))
        return raw, 1.0 if ok else 0.6, notes if ok else ["Unusual invoice number format"], "found"
    if name == "place_of_supply":
        code = state_code_from_text(raw)
        return code or raw, 1.0 if code else 0.7, notes if code else ["State not recognised"], "found"
    if name == "currency":
        up = raw.upper()
        cur = "INR" if any(t in up for t in ("INR", "RS", "₹", "RUPEE")) else up[:3]
        return cur, 1.0, notes, "found"
    return raw, 1.0, notes, "found"


def _value_in_evidence(name: str, raw: str, evidence: str) -> bool:
    if name in AMOUNT_FIELDS:
        target = to_decimal(raw)
        cleaned = re.sub(r"₹|\bRs\.?|\bINR\b", " ", evidence, flags=re.I)
        return target is not None and any(to_decimal(m.group(0)) == target for m in AMOUNT_PATTERN.finditer(cleaned))
    if name in DATE_FIELDS:
        target = parse_date(raw)
        return target is not None and any(parse_date(m.group(1)) == target for m in DATE_PATTERN.finditer(evidence))
    if name == "currency":
        return bool(re.search(r"₹|\bRs\.?|\bINR\b|rupee", evidence, re.I))
    return squash(raw) in squash(evidence)


def _locate(name: str, raw: str, evidence: str | None, items: list[TextItem]) -> TextItem | None:
    ev = squash(evidence)
    for it in items:  # prefer the item that holds the evidence and the value
        if ev and squash(it.text) and squash(it.text) in ev and _value_in_evidence(name, raw, it.text):
            return it
    for it in items:
        if _value_in_evidence(name, raw, it.text):
            return it
    return None


@dataclass
class _Source:
    raw: str
    evidence: str | None
    method: str
    method_conf: float
    page: int | None = None
    bbox: tuple | None = None
    source_conf: float | None = None


def _label_supported(name: str, item: TextItem, pages: list[PageText]) -> bool:
    """Is there a label for this field on the value's row or the row just above it?

    Guards against a real failure seen in testing: a model reported the vendor's PIN code
    "562114" as the invoice number (with made-up evidence). The digits are printed — in the
    address — so a value-only check would accept them. Requiring a field label next to the value
    rejects it.
    """
    patterns = LABELS.get(name)
    if not patterns:
        return True  # self-identifying fields (GSTIN, vendor name, currency) have no label requirement
    for page in pages:
        if page.page != item.page:
            continue
        for idx, row in enumerate(page.rows):
            if any(i is item for i in row.items):
                # value row + up to 2 rows above; match per phrase (some label patterns are anchored to a
                # phrase start, e.g. "Dated", and a row can join unrelated columns)
                nearby = [it.text for r in page.rows[max(0, idx - 2): idx + 1] for it in r.items]
                return any(p.search(t) for p in patterns for t in nearby)
    return False


def _ground(name: str, src: _Source, doc_squashed: str, items: list[TextItem], pages: list[PageText]) -> tuple[bool, str]:
    ev = src.evidence or src.raw
    if src.method == "rule_parser" and src.bbox is not None:
        # The rule parser only emits values it located spatially next to their label (or
        # self-identifying patterns), so it is grounded by construction; just confirm it's printed.
        if squash(ev) in doc_squashed:
            return True, ev
        # label and value sit on different rows: show the verbatim value line as evidence
        for it in items:
            if _value_in_evidence(name, src.raw, it.text):
                return True, it.text
    if squash(ev) and squash(ev) in doc_squashed and _value_in_evidence(name, src.raw, ev):
        return True, ev
    # Evidence was paraphrased/invented: accept the value only where it is printed next to a label for this field.
    for it in items:
        if _value_in_evidence(name, src.raw, it.text) and _label_supported(name, it, pages):
            return True, it.text
    return False, ev


def _finalise_field(name: str, primary: _Source | None, secondary: _Source | None, pages: list[PageText],
                    doc_squashed: str, items: list[TextItem], mean_conf: float) -> FieldValue:
    notes: list[str] = []
    chosen: _Source | None = None
    evidence = None
    if primary is not None:
        ok, evidence = _ground(name, primary, doc_squashed, items, pages)
        if ok:
            chosen = primary
        else:
            notes.append(f"{primary.method} proposed '{primary.raw}', which does not appear in the document — discarded")
    if chosen is None and secondary is not None:
        ok, ev2 = _ground(name, secondary, doc_squashed, items, pages)
        if ok:
            chosen, evidence = secondary, ev2
            if primary is None and secondary.method == "rule_parser":
                notes.append("Not reported by the LLM; found by the rule parser")
            secondary.method_conf = min(secondary.method_conf, 0.8)
    if chosen is None:
        if notes:
            return FieldValue(status="ungrounded", notes=notes, method=primary.method if primary else None)
        status = "unreadable" if label_present(name, pages) and name not in AMOUNT_FIELDS - {"grand_total"} else "absent"
        msg = "Label is printed but no readable value was found next to it" if status == "unreadable" else "Not present in the document"
        return FieldValue(status=status, notes=[msg])

    value, validity, vnotes, status = _normalise(name, chosen.raw)
    notes += vnotes
    item = None
    if chosen.page is None or chosen.source_conf is None:
        item = _locate(name, chosen.raw, evidence, items)
    page = chosen.page or (item.page if item else None)
    bbox = chosen.bbox or (item.bbox if item else None)
    text_conf = chosen.source_conf if chosen.source_conf is not None else (item.conf if item else mean_conf)
    if name in ("vendor_gstin", "buyer_gstin") and validity < 1.0 and text_conf >= 0.999:
        # Read from a digital text layer, so the *reading* is certain: an invalid GSTIN here is what
        # the vendor printed — a compliance failure for the vendor stage, not an extraction doubt.
        validity = 1.0
        notes.append("Read from the PDF text layer — the GSTIN as printed is invalid (compliance check will flag it)")

    method_conf = chosen.method_conf
    # Second, independent guard: a labelled field (invoice no., PO, dates, totals) reported for a
    # document that prints no such label at all is suspicious — never trust it automatically.
    if name in LABELS and not label_present(name, pages):
        method_conf = min(method_conf, 0.5)
        notes.append("No label for this field is printed in the document — value needs human confirmation")
    other = secondary if chosen is primary else primary
    agreement = None
    if other is not None and status == "found":
        other_value = _normalise(name, other.raw)[0]
        if other_value == value:
            agreement = 1.0
            method_conf = max(method_conf, 0.97)
        else:
            agreement = 0.0
            method_conf = min(method_conf, 0.6)
            notes.append(f"Methods disagree: {chosen.method} read '{chosen.raw}', {other.method} read '{other.raw}'")
    confidence = round(min(text_conf, validity, method_conf), 3) if status == "found" else 0.0
    breakdown = {"text": round(text_conf, 3), "validity": validity, "method": round(method_conf, 3)}
    if agreement is not None:
        breakdown["agreement"] = agreement
    return FieldValue(value=value, raw=chosen.raw, status=status, confidence=confidence, page=page,
                      evidence=evidence, bbox=[round(float(b), 1) for b in bbox] if bbox else None,
                      method=chosen.method, confidence_breakdown=breakdown, notes=notes)


# ---------------------------------------------------------------------------- line items
def _lines_from_parser(parsed: ParseResult) -> list[LineItem]:
    return [LineItem(line_no=ln.line_no, description=ln.description, hsn_sac=ln.hsn_sac, quantity=str(to_decimal(ln.quantity)),
                     uom=ln.uom, unit_price=str(to_decimal(ln.unit_price)), line_total=str(to_decimal(ln.line_total)),
                     evidence=ln.evidence, page=ln.page, confidence=ln.conf) for ln in parsed.lines]


def _lines_from_llm(raw_lines: list[dict], doc_squashed: str, items: list[TextItem], mean_conf: float, warnings: list[str]) -> list[LineItem]:
    out: list[LineItem] = []
    for n, ln in enumerate(raw_lines, 1):
        desc = (ln.get("description") or "").strip()
        total = to_decimal(ln.get("line_total"))
        qty, price = to_decimal(ln.get("quantity")), to_decimal(ln.get("unit_price"))
        grounded_desc = bool(desc) and squash(desc)[:25] in doc_squashed
        grounded_total = total is not None and any(_value_in_evidence("grand_total", str(total), it.text) for it in items)
        if not (grounded_desc or grounded_total):
            warnings.append(f"LLM line {n} ('{desc[:40]}') not found in document text — discarded")
            continue
        disc = parse_discount(ln.get("discount"))
        if qty is not None and price is not None and disc.kind:
            eff = effective_unit_price(qty, price, discount_amount=disc.value if disc.kind == "amount" else None,
                                       discount_pct=disc.value if disc.kind == "pct" else None,
                                       discount_per_unit=disc.value if disc.kind == "per_unit" else None)
            expected_total = eff.net_line_total
        else:
            expected_total = qty * price if qty is not None and price is not None else None
        arithmetic_ok = expected_total is not None and total is not None and abs(expected_total - total) <= Decimal("1")
        conf = round(mean_conf * (0.95 if arithmetic_ok and grounded_desc and grounded_total else 0.6), 3)
        # Model output is untrusted: normalise every value (e.g. "18%" → 18) before it can reach a Decimal column.
        rate = to_decimal(re.sub(r"[%\s]", "", str(ln.get("gst_rate") or "")))
        hsn = re.sub(r"\D", "", str(ln.get("hsn_sac") or "")) or None
        out.append(LineItem(line_no=len(out) + 1, description=desc or None, item_code=(ln.get("item_code") or None),
                            hsn_sac=hsn if hsn and 4 <= len(hsn) <= 8 else None,
                            quantity=str(qty) if qty is not None else None, uom=(ln.get("uom") or None),
                            unit_price=str(price) if price is not None else None, gst_rate=str(rate) if rate is not None else None,
                            discount_raw=ln.get("discount"),
                            discount_amount=str(disc.value) if disc.kind == "amount" else None,
                            discount_pct=str(disc.value) if disc.kind == "pct" else None,
                            discount_per_unit=str(disc.value) if disc.kind == "per_unit" else None,
                            line_total=str(total) if total is not None else None, evidence=ln.get("evidence"), confidence=conf))
    return out


# ---------------------------------------------------------------------------- main
def extract_document(pages: list[PageText], *, router: LlmRouter | None, buyer_name: str, buyer_gstin: str,
                     critical_fields: list[str]) -> DocumentExtraction:
    groups = detect_boundaries(pages, buyer_gstin)
    result = DocumentExtraction(invoices=[])
    llm_totals = {"tokens_in": 0, "tokens_out": 0, "calls": 0, "cached": 0, "provider": None, "model": None}
    doc_types: list[str] = []

    for group in groups:
        items = [it for p in group for it in p.items]
        doc_text = "\n\n".join(p.text for p in group)
        doc_squashed = squash(doc_text)
        total_len = sum(len(i.text) for i in items) or 1
        mean_conf = sum(i.conf * len(i.text) for i in items) / total_len
        parsed = OfflineParser(group, buyer_gstin, buyer_name).parse()
        warnings: list[str] = []

        llm: LlmResult | None = None
        llm_attempts: list[dict] = []
        if router is not None and router.enabled:
            try:
                llm = router.complete_json(task="extract_invoice", version=EXTRACTION_VERSION,
                                           system=extraction_system_prompt(buyer_name, buyer_gstin),
                                           user=extraction_user_prompt(doc_text), schema=EXTRACTION_SCHEMA,
                                           validate=validate_extraction)
                llm_attempts = llm.attempts
                llm_totals.update(provider=llm.provider, model=llm.model)
                llm_totals["tokens_in"] += llm.tokens_in
                llm_totals["tokens_out"] += llm.tokens_out
                llm_totals["calls"] += 1
                llm_totals["cached"] += int(llm.cached)
            except AllProvidersFailed as exc:
                llm_attempts = exc.attempts
                warnings.append("All LLM providers were unavailable — extracted with the offline rule parser only.")

        method_label = f"llm:{llm.provider}/{llm.model}" if llm else "rule_parser"
        llm_fields = (llm.data.get("fields") or {}) if llm else {}
        fields: dict[str, FieldValue] = {}
        for name in HEADER_FIELDS:
            off: Candidate | None = parsed.fields.get(name)
            off_src = _Source(raw=off.raw, evidence=off.evidence, method="rule_parser", method_conf=off.method_conf,
                              page=off.page, bbox=off.bbox, source_conf=off.source_conf) if off else None
            llm_src = None
            lf = llm_fields.get(name) or {}
            if lf.get("value") not in (None, ""):
                conf = lf.get("confidence")
                llm_src = _Source(raw=str(lf["value"]), evidence=lf.get("evidence"), method=method_label,
                                  method_conf=float(conf) if isinstance(conf, (int, float)) and 0 <= conf <= 1 else 0.9)
            primary, secondary = (llm_src, off_src) if llm else (off_src, None)
            fields[name] = _finalise_field(name, primary, secondary, group, doc_squashed, items, mean_conf)

        lines = _lines_from_llm(llm.data.get("line_items") or [], doc_squashed, items, mean_conf, warnings) if llm else []
        if not lines:
            lines = _lines_from_parser(parsed)

        doc_type = (llm.data.get("document_type") if llm else None) or ("invoice" if parsed.is_invoice_like else "other")
        doc_types.append(doc_type)
        crit = [fields[f].confidence if fields.get(f) and fields[f].status == "found" else 0.0 for f in critical_fields if f in fields]
        result.invoices.append(ExtractedInvoice(
            page_start=group[0].page, page_end=group[-1].page, document_type=doc_type, fields=fields, line_items=lines,
            method=method_label, llm_attempts=llm_attempts, overall_confidence=round(sum(crit) / len(crit), 3) if crit else 0.0,
            warnings=warnings))

    result.llm = llm_totals
    result.document_type = doc_types[0] if doc_types else None
    # The whole document is "not an invoice" only if no group looks like one.
    has_invoice_signals = any(
        inv.document_type not in NON_INVOICE_TYPES
        or any(inv.fields[f].status == "found" for f in ("invoice_number", "grand_total", "vendor_gstin"))
        for inv in result.invoices)
    result.not_an_invoice = not has_invoice_signals
    return result
