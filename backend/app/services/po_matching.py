"""Stage 10 — PO identification, line matching, price checks and cumulative PO balance (EC-4, EC-5).

Flow:
  1. Identify the PO: explicit reference → validate (exists, same vendor, open, currency);
     no reference → "implied" only if exactly one open PO of the vendor matches every line (flagged).
  2. Match each invoice line to a PO line (item code / description / HSN / price), one-to-one.
  3. Lines left unmatched may be BUNDLES of several PO lines: an LLM proposes the components, then
     Python verifies them (components exist, unit prices add up within tolerance, descriptions agree).
     Offline, a deterministic subset-sum search proposes instead. Anything ambiguous → review.
  4. Price per matched line vs PO price (PO override or configured tolerance) → PRICE_VARIANCE.
  5. Cumulative billing vs the PO, evaluated and reserved atomically (allocation_repo.reserve).
"""
from __future__ import annotations

import difflib
import itertools
from collections import Counter
import logging
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.llm.prompts import BUNDLE_SCHEMA, BUNDLE_SYSTEM, BUNDLE_VERSION, bundle_user_prompt, validate_bundle
from app.llm.router import AllProvidersFailed, LlmRouter
from app.models import Invoice, InvoiceItem, PoItem, PurchaseOrder
from app.repositories.allocation_repo import AllocationOutcome, reserve
from app.services.checks import CheckResult, issue, passed
from app.utils.discounts import EffectivePrice, effective_unit_price
from app.utils.money import format_inr, pct_diff, q2, fmt_num
from app.utils.normalize import normalize_po_number
from app.utils.parsing import squash

log = logging.getLogger("apnexus.po")
STAGE = "po_match"
Z = Decimal("0")
_STOP = {"of", "the", "and", "with", "for", "in", "a", "an", "pack", "box", "set", "nos", "x", "per"}


# ---------------------------------------------------------------------------- line similarity
def _tokens(text: str | None) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if w not in _STOP and len(w) > 1}


def _code_in(code: str | None, desc: str | None) -> bool:
    """'VEW-HPK-200' matches a description containing 'HPK-200' (vendor prefix dropped)."""
    if not code or not desc:
        return False
    parts = [p for p in code.split("-") if p]
    core = _alnum("".join(parts[1:]) if len(parts) > 1 else code)
    return len(core) >= 4 and core in _alnum(desc)


def _alnum(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def line_score(inv: InvoiceItem, po: PoItem) -> tuple[float, str]:
    """Best evidence wins: exact item code, the PO item code printed in the description, or description similarity."""
    if inv.item_code and po.item_code and _alnum(inv.item_code) == _alnum(po.item_code):
        return 1.0, "item_code"
    a, b = _tokens(inv.description), _tokens(po.description)
    jacc = len(a & b) / len(a | b) if a and b else 0.0
    seq = difflib.SequenceMatcher(None, squash(inv.description), squash(po.description)).ratio()
    desc = max(jacc, seq)
    if inv.hsn_sac and po.hsn_sac and inv.hsn_sac == po.hsn_sac:
        desc = min(1.0, desc + 0.1)
    options = [(round(desc, 3), "description")]
    if _code_in(po.item_code, inv.description):
        options.append((0.97, "item_code_in_description"))
    return max(options)


# ---------------------------------------------------------------------------- identity helpers
_UOM_ALIASES = {"NO": "NOS", "NOS": "NOS", "NUMBER": "NOS", "NUMBERS": "NOS", "PC": "NOS", "PCS": "NOS", "PIECE": "NOS",
                "PIECES": "NOS", "UNIT": "NOS", "UNITS": "NOS", "EA": "NOS", "EACH": "NOS", "REAMS": "REAM", "BOXES": "BOX",
                "PACKS": "PACK", "SETS": "SET", "MONTHS": "MONTH", "TRIPS": "TRIP", "KGS": "KG", "LTRS": "LTR"}


def norm_uom(uom: str | None) -> str | None:
    if not uom:
        return None
    u = re.sub(r"[^A-Z]", "", uom.upper())
    return _UOM_ALIASES.get(u, u) or None


def spec_signature(desc: str | None) -> list[str]:
    """Numeric specification tokens in order of appearance ('Core i5, 16GB' → ['5', '16']).
    Taken from the text WITH separators: squashing first would merge 'i5, 16GB' into '516'."""
    return re.findall(r"\d+", (desc or "").lower())


def effective(it: InvoiceItem) -> EffectivePrice | None:
    if it.unit_price is None:
        return None
    return effective_unit_price(it.quantity, it.unit_price, discount_amount=it.discount, discount_pct=it.discount_pct,
                                discount_per_unit=it.discount_per_unit)


def _line_record(it: InvoiceItem, score: float | None, how: str | None) -> dict:
    eff = effective(it)
    return {"line_no": it.line_no, "description": it.description, "quantity": _s(it.quantity), "uom": it.uom,
            "printed_unit_price": _s(it.unit_price), "effective_unit_price": str(q2(eff.effective_unit_price)) if eff else None,
            "discount": eff.as_dict() if eff and eff.discounted else None, "line_total": _s(it.line_total),
            "match_score": score, "match_method": how}


def can_aggregate(extra: InvoiceItem, anchor: InvoiceItem, po_item: PoItem, extra_scores: list[tuple[float, PoItem]],
                  min_score: float) -> tuple[bool, str]:
    """May `extra` be combined with `anchor` on `po_item`? Conservative: same product, same spec, same unit."""
    best_score, best_po = extra_scores[0]
    if best_po.id != po_item.id or best_score < min_score:
        return False, "it is not this PO line's product"
    runner_up = next((sc for sc, pi in extra_scores[1:] if pi.id != po_item.id), 0.0)
    if best_score - runner_up < 0.05:
        return False, f"it fits more than one PO line equally well ({best_score:.2f} vs {runner_up:.2f})"
    spec_x, spec_a, spec_p = Counter(spec_signature(extra.description)), Counter(spec_signature(anchor.description)), \
        Counter(spec_signature(po_item.description))
    if spec_x != spec_a or any(spec_x[k] > spec_p[k] for k in spec_x):
        return False, (f"its specification numbers {sorted(spec_x.elements())} differ from line {anchor.line_no}'s "
                       f"{sorted(spec_a.elements())} / the PO line's {sorted(spec_p.elements())} — similar but distinct products")
    units = {u for u in (norm_uom(extra.uom), norm_uom(anchor.uom), norm_uom(po_item.uom)) if u}
    if len(units) > 1:
        return False, f"units of measurement differ ({extra.uom or '-'} vs {anchor.uom or '-'} vs PO {po_item.uom}) — not converted"
    return True, "same product, specification and unit"


# ---------------------------------------------------------------------------- results
@dataclass
class LineComparison:
    invoice_line_no: int
    description: str | None
    match: str  # matched | bundled | unmatched | ambiguous
    method: str | None = None
    confidence: float | None = None
    po_lines: list[dict] = field(default_factory=list)  # [{po_item_id, line_no, description, qty_per_unit, po_qty, po_price}]
    invoice_qty: Decimal | None = None
    invoice_price: Decimal | None = None
    po_price: Decimal | None = None
    price_variance_pct: Decimal | None = None
    billed_qty_by_item: dict[int, Decimal] = field(default_factory=dict)
    note: str | None = None
    invoice_lines: list[dict] = field(default_factory=list)  # original invoice lines (audit), incl. printed vs effective price
    aggregated: bool = False
    price_text: str | None = None

    def as_dict(self) -> dict:
        return {"invoice_line_no": self.invoice_line_no, "description": self.description, "match": self.match,
                "method": self.method, "confidence": self.confidence, "po_lines": self.po_lines,
                "invoice_qty": _s(self.invoice_qty), "invoice_price": _s(self.invoice_price), "po_price": _s(self.po_price),
                "price_variance_pct": _s(self.price_variance_pct),
                "billed_qty_by_item": {str(k): str(v) for k, v in self.billed_qty_by_item.items()}, "note": self.note,
                "invoice_lines": self.invoice_lines, "aggregated": self.aggregated}


def _s(v):
    return str(v) if v is not None else None


@dataclass
class PoMatchResult:  # noqa: D101
    po: PurchaseOrder | None
    identification: str  # explicit | implied | none
    lines: list[LineComparison] = field(default_factory=list)
    allocation: AllocationOutcome | None = None
    billed_qty_by_item: dict[int, Decimal] = field(default_factory=dict)
    mapping_confidence: float | None = None
    match_type: str | None = None


# ---------------------------------------------------------------------------- PO identification
def _open_pos(db: Session, vendor_id: int) -> list[PurchaseOrder]:
    return list(db.scalars(select(PurchaseOrder).where(PurchaseOrder.vendor_id == vendor_id, PurchaseOrder.status == "open")))


def _assign(items: list[InvoiceItem], po_items: list[PoItem], min_score: float) -> tuple[dict[int, tuple[PoItem, float, str]], list[InvoiceItem]]:
    """Greedy one-to-one assignment by best score."""
    pairs = sorted(((line_score(i, p), i, p) for i in items for p in po_items), key=lambda t: -t[0][0])
    used_inv, used_po, out = set(), set(), {}
    for (score, how), i, p in pairs:
        if score < min_score or i.id in used_inv or p.id in used_po:
            continue
        out[i.id] = (p, score, how)
        used_inv.add(i.id)
        used_po.add(p.id)
    return out, [i for i in items if i.id not in used_inv]


def identify_po(db: Session, inv: Invoice, vendor_id: int | None, *, allow_implied: bool, min_score: float) -> tuple[PurchaseOrder | None, str, list[CheckResult]]:
    checks: list[CheckResult] = []
    ref = normalize_po_number(inv.po_number)
    if ref:
        po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number == ref))
        if po is None:
            others = [p.po_number for p in _open_pos(db, vendor_id)] if vendor_id else []
            checks.append(issue(STAGE, "PO_EXISTS", "fail", "PO_NOT_FOUND", "high",
                                f"PO {ref} quoted on the invoice does not exist" + (f"; vendor's open POs: {', '.join(others)}" if others else ""),
                                actual=ref, evidence={"vendor_open_pos": others}))
            return None, "explicit", checks
        checks.append(passed(STAGE, "PO_EXISTS", f"PO {ref} found (quoted on the invoice)", evidence={"po_id": po.id}))
        return po, "explicit", checks
    if not allow_implied or vendor_id is None:
        checks.append(issue(STAGE, "PO_EXISTS", "fail", "PO_REFERENCE_MISSING", "high",
                            "Invoice quotes no PO reference" + ("" if allow_implied else " (implied matching disabled)")))
        return None, "none", checks
    candidates = []
    for po in _open_pos(db, vendor_id):
        matched, unmatched = _assign(list(inv.items), list(po.items), min_score)
        if inv.items and not unmatched:
            candidates.append((po, sum(s for _, s, _ in matched.values()) / len(matched)))
    if len(candidates) == 1:
        po, score = candidates[0]
        checks.append(issue(STAGE, "PO_EXISTS", "warn", "PO_REFERENCE_IMPLIED", "medium",
                            f"No PO quoted; {po.po_number} is the vendor's only open PO matching every invoice line "
                            f"(average line similarity {score:.2f}) — implied, confirm with the requester",
                            evidence={"po_id": po.id, "score": round(score, 3)}))
        return po, "implied", checks
    msg = ("Invoice quotes no PO reference and no open PO of this vendor matches its lines" if not candidates else
           f"Invoice quotes no PO reference and {len(candidates)} open POs could match — ambiguous: "
           + ", ".join(p.po_number for p, _ in candidates))
    checks.append(issue(STAGE, "PO_EXISTS", "fail", "PO_AMBIGUOUS" if candidates else "PO_REFERENCE_MISSING", "high", msg,
                        evidence={"candidates": [p.po_number for p, _ in candidates]}))
    return None, "none", checks


# ---------------------------------------------------------------------------- bundles
def _keyword_overlap(bundle_desc: str | None, po: PoItem) -> bool:
    b = squash(bundle_desc)
    return any(len(t) >= 4 and (t in b or t[:4] in b) for t in _tokens(po.description))


def _bundle_offline(line: InvoiceItem, candidates: list[PoItem], tol_pct: Decimal,
                    unit_price: Decimal | None = None) -> tuple[list[tuple[PoItem, Decimal]] | None, str]:
    """Deterministic proposal: subsets of candidate lines, 1 unit each, whose names appear in the bundle
    description and whose PO unit prices add up to the bundle's (effective) unit price. Must be unique."""
    unit_price = unit_price if unit_price is not None else line.unit_price
    if unit_price is None:
        return None, "bundle has no unit price"
    named = [p for p in candidates if _keyword_overlap(line.description, p)]
    fits = []
    for size in range(2, min(5, len(named)) + 1):
        for combo in itertools.combinations(named, size):
            total = sum((p.unit_price for p in combo), Z)
            if total and abs(pct_diff(unit_price, total) or Z) <= tol_pct:
                fits.append(combo)
    if len(fits) == 1:
        return [(p, Decimal("1")) for p in fits[0]], "unique combination of named PO lines whose prices add up"
    return None, ("no combination of named PO lines adds up to the bundle price" if not fits
                  else f"{len(fits)} different combinations fit — ambiguous")


def _bundle_llm(router: LlmRouter, line: InvoiceItem, candidates: list[PoItem]) -> tuple[list[tuple[PoItem, Decimal]] | None, float, str, list]:
    by_no = {p.line_no: p for p in candidates}
    try:
        res = router.complete_json(
            task="map_bundle", version=BUNDLE_VERSION, system=BUNDLE_SYSTEM, schema=BUNDLE_SCHEMA, validate=validate_bundle,
            user=bundle_user_prompt({"description": line.description, "hsn_sac": line.hsn_sac, "quantity": str(line.quantity)},
                                    [{"po_line_no": p.line_no, "item_code": p.item_code, "description": p.description,
                                      "hsn_sac": p.hsn_sac} for p in candidates]), max_output_tokens=1200)
    except AllProvidersFailed as exc:
        return None, 0.0, "LLM unavailable — " + str(exc)[:100], exc.attempts
    d = res.data
    comps, seen = [], set()
    for c in d.get("components", []):
        p = by_no.get(c["po_line_no"])
        try:
            qpu = Decimal(str(c.get("quantity_per_unit") or "1"))
        except Exception:
            qpu = Z
        if p is None or p.id in seen or qpu <= 0:
            return None, 0.0, f"LLM proposed an invalid component (PO line {c.get('po_line_no')}) — rejected", res.attempts
        seen.add(p.id)
        comps.append((p, qpu))
    conf = float(d.get("confidence") or 0)
    if d.get("ambiguous") or conf < 0.7 or len(comps) < 2:
        return None, conf, "LLM judged the mapping ambiguous: " + (d.get("explanation") or "")[:200], res.attempts
    return comps, conf, (d.get("explanation") or "")[:300], res.attempts


# ---------------------------------------------------------------------------- main
def match_po(db: Session, inv: Invoice, vendor_id: int | None, *, router: LlmRouter | None, price_tol: Decimal,
             qty_tol: Decimal, rounding: Decimal, min_score: float, allow_implied: bool,
             review_bundles: bool, reserve_balance: bool = True,
             defer_reason: str | None = None) -> tuple[list[CheckResult], PoMatchResult]:
    po, how, checks = identify_po(db, inv, vendor_id, allow_implied=allow_implied, min_score=min_score)
    result = PoMatchResult(po=po, identification=how)
    if po is None:
        return checks, result

    # PO header checks ----------------------------------------------------------------------
    if vendor_id is not None and po.vendor_id != vendor_id:
        checks.append(issue(STAGE, "PO_VENDOR", "fail", "PO_VENDOR_MISMATCH", "high",
                            f"{po.po_number} belongs to {po.vendor.vendor_code} {po.vendor.legal_name}, not to this invoice's vendor",
                            evidence={"po_vendor_id": po.vendor_id, "invoice_vendor_id": vendor_id}))
        return checks, result
    if po.status != "open":
        checks.append(issue(STAGE, "PO_STATUS", "fail", "PO_CLOSED" if po.status == "closed" else "PO_CANCELLED",
                            "high" if po.status == "closed" else "critical",
                            f"{po.po_number} is {po.status} — no further invoices can be booked against it", actual=po.status))
        return checks, result
    checks.append(passed(STAGE, "PO_STATUS", f"{po.po_number} is open"))
    if inv.currency and inv.currency != po.currency:
        checks.append(issue(STAGE, "PO_CURRENCY", "fail", "PO_CURRENCY_MISMATCH", "high",
                            f"Invoice currency {inv.currency} ≠ PO currency {po.currency}"))

    tol = po.price_tolerance_pct if po.price_tolerance_pct is not None else price_tol
    tol_src = f"PO-specific {tol}%" if po.price_tolerance_pct is not None else f"policy {tol}%"
    items = list(inv.items)
    if not items:
        checks.append(issue(STAGE, "LINE_MATCH", "uncertain", "LINES_NOT_AVAILABLE", "high",
                            "No invoice line items — cannot reconcile against PO lines"))
        return checks, result

    # Line matching: one-to-one first, then conservative many-to-one --------------------------------------
    po_items = list(po.items)
    assigned, unmatched = _assign(items, po_items, min_score)
    used_po_ids = {p.id for p, _, _ in assigned.values()}
    groups: dict[int, list[tuple[InvoiceItem, float, str]]] = {}
    anchors: dict[int, InvoiceItem] = {}
    for it in items:
        if it.id in assigned:
            p, score, how_m = assigned[it.id]
            groups[p.id] = [(it, score, how_m)]
            anchors[p.id] = it
    still_unmatched: list[InvoiceItem] = []
    blocked: list[tuple[InvoiceItem, str]] = []
    for it in unmatched:
        scored = sorted(((line_score(it, pi)[0], pi) for pi in po_items), key=lambda t: -t[0])
        best_score, best_po = scored[0] if scored else (0.0, None)
        if best_po is None or best_score < min_score:
            still_unmatched.append(it)  # may be a bundle
            continue
        if best_po.id not in groups:
            still_unmatched.append(it)
            continue
        ok, why = can_aggregate(it, anchors[best_po.id], best_po, scored, min_score)
        if ok:
            groups[best_po.id].append((it, best_score, "split_line_aggregate"))
        else:
            blocked.append((it, f"resembles PO line {best_po.line_no} ({best_po.description[:40]}) but {why}"))
    po_by_id = {pi.id: pi for pi in po_items}
    for po_id, members in groups.items():
        p = po_by_id[po_id]
        for it, score, how_m in members:
            it.matched_po_item_id, it.match_method, it.match_confidence = p.id, how_m, score
        qty = sum((m[0].quantity for m in members if m[0].quantity is not None), Z)
        effs = [(m[0], effective(m[0])) for m in members]
        value = sum((m.quantity * e.effective_unit_price for m, e in effs if e and m.quantity is not None), Z)
        price = (value / qty).quantize(Decimal("0.0001")) if qty else None
        anchor = members[0][0]
        lc = LineComparison(min(m[0].line_no for m in members), anchor.description, "matched", members[0][2],
                            min(m[1] for m in members),
                            [{"po_item_id": p.id, "line_no": p.line_no, "description": p.description, "qty_per_unit": "1",
                              "po_qty": str(p.quantity), "po_price": str(p.unit_price)}],
                            qty if qty else anchor.quantity, price, p.unit_price,
                            invoice_lines=[_line_record(m[0], m[1], m[2]) for m in members], aggregated=len(members) > 1)
        if len(members) == 1:
            e = effs[0][1]
            lc.price_text = e.describe() if e else None
            lc.method = members[0][2]
        else:
            lc.method = "split_line_aggregate"
            lc.price_text = f"weighted {format_inr(price)} over lines " + ", ".join(str(m[0].line_no) for m in members)
            lc.note = (f"Invoice lines {', '.join(str(m[0].line_no) for m in members)} are the same product "
                       f"(same specification and unit) — aggregated to {fmt_num(qty)} {p.uom} for PO line {p.line_no}")
        if qty:
            lc.billed_qty_by_item = {p.id: qty}
        result.lines.append(lc)
    for it, why in blocked:
        result.lines.append(LineComparison(it.line_no, it.description, "ambiguous", invoice_qty=it.quantity,
                                           invoice_price=effective(it).effective_unit_price if effective(it) else None,
                                           note=why, invoice_lines=[_line_record(it, None, None)]))
    unmatched = still_unmatched

    # Bundles ----------------------------------------------------------------------------------------
    for it in unmatched:
        candidates = [p for p in po.items if p.id not in used_po_ids]
        eff_b = effective(it)
        lc = LineComparison(it.line_no, it.description, "unmatched", invoice_qty=it.quantity,
                            invoice_price=eff_b.effective_unit_price if eff_b else None, invoice_lines=[_line_record(it, None, None)])
        if len(candidates) >= 2:
            comps, conf, why, method, attempts = None, 0.0, "", "", []
            if router is not None and router.enabled:
                db.commit()  # release the write lock before a network call (SQLite: one writer at a time)
                comps, conf, why, attempts = _bundle_llm(router, it, candidates)
                method = "bundle:llm"
            if comps is None and not (router is not None and router.enabled and attempts and "ambiguous" in why):
                off, off_why = _bundle_offline(it, candidates, tol, eff_b.effective_unit_price if eff_b else None)
                if off is not None:
                    comps, conf, why, method = off, 0.85, off_why, "bundle:subset_sum"
                elif not why:
                    why = off_why
            if comps is not None:
                lc = _validate_bundle(it, comps, conf, method, why, tol)
                lc.invoice_price = eff_b.effective_unit_price if eff_b else lc.invoice_price
                lc.price_text = eff_b.describe() if eff_b and eff_b.discounted else None
                lc.invoice_lines = [_line_record(it, None, method)]
                lc.note = (lc.note or "") + (f" [LLM attempts: {', '.join(a['provider'] + ' ' + a['outcome'] for a in attempts)}]" if attempts and method == "bundle:llm" else "")
                if lc.match == "bundled":
                    used_po_ids |= {c["po_item_id"] for c in lc.po_lines}
                    it.match_method, it.match_confidence = method, conf
            else:
                lc.match, lc.note = "ambiguous", why
        result.lines.append(lc)
    result.lines.sort(key=lambda lc: lc.invoice_line_no)

    for lc in result.lines:
        for k, v in lc.billed_qty_by_item.items():
            result.billed_qty_by_item[k] = result.billed_qty_by_item.get(k, Z) + v

    # Line findings -------------------------------------------------------------------------------------
    for lc in result.lines:
        label = f"Line {lc.invoice_line_no} ({(lc.description or '')[:45]})"
        if lc.match == "matched":
            po_line = lc.po_lines[0]
            if lc.aggregated:
                label = f"Lines {', '.join(str(x['line_no']) for x in lc.invoice_lines)} ({(lc.description or '')[:40]})"
                checks.append(passed(STAGE, "LINE_MATCH", f"{label} ↔ PO line {po_line['line_no']}: {lc.note}",
                                     evidence={"invoice_lines": lc.invoice_lines}))
            else:
                checks.append(passed(STAGE, "LINE_MATCH", f"{label} ↔ PO line {po_line['line_no']} ({lc.method}, {lc.confidence:.2f})"))
            _price_check(checks, lc, label, tol, tol_src)
            if lc.aggregated:  # an aggregate must not hide one over-priced line behind a cheaper one
                for rec in lc.invoice_lines:
                    eff_p = Decimal(rec["effective_unit_price"]) if rec["effective_unit_price"] else None
                    var_l = pct_diff(eff_p, lc.po_price) if eff_p is not None else None
                    if var_l is not None and var_l > tol and not any(c.finding == "PRICE_VARIANCE" and c.evidence.get("po_item_ids") ==
                                                                      [po_line["po_item_id"]] for c in checks):
                        impact = q2((eff_p - lc.po_price) * Decimal(rec["quantity"] or "0"))
                        checks.append(issue(STAGE, "PRICE", "warn", "PRICE_VARIANCE", "high",
                                            f"Line {rec['line_no']} within the aggregate: {format_inr(eff_p)} vs PO "
                                            f"{format_inr(lc.po_price)} = +{var_l}% (tolerance {tol_src}); impact {format_inr(impact)}",
                                            expected=lc.po_price, actual=eff_p,
                                            evidence={"variance_pct": str(var_l), "tolerance_pct": str(tol), "impact": str(impact),
                                                      "po_item_ids": [po_line["po_item_id"]], "quantity": rec["quantity"],
                                                      "invoice_line_no": rec["line_no"]}))
        elif lc.match == "bundled":
            comp = " + ".join(f"line {c['line_no']}" for c in lc.po_lines)
            checks.append(passed(STAGE, "BUNDLE_MAPPING", f"{label} is a bundle of PO {comp} ({lc.method}, confidence {lc.confidence:.2f}); "
                                 f"{lc.note}", evidence=lc.as_dict()))
            if review_bundles:
                checks.append(issue(STAGE, "BUNDLE_MAPPING", "warn", "BUNDLE_REVIEW_REQUIRED", "medium",
                                    f"{label}: policy requires a human to confirm every bundle mapping"))
            _price_check(checks, lc, label, tol, tol_src, bundle=True)
        elif lc.match == "ambiguous" and lc.note and lc.note.startswith("resembles PO line"):
            checks.append(issue(STAGE, "LINE_MATCH", "warn", "LINE_MATCH_AMBIGUOUS", "high",
                                f"{label} {lc.note}; not combined — a person must confirm", evidence=lc.as_dict()))
        elif lc.match == "ambiguous":
            checks.append(issue(STAGE, "BUNDLE_MAPPING", "warn", "BUNDLE_MAPPING_AMBIGUOUS", "high",
                                f"{label} looks like a bundle but could not be mapped reliably: {lc.note}", evidence=lc.as_dict()))
        else:
            checks.append(issue(STAGE, "LINE_MATCH", "fail", "INVOICE_LINE_NOT_ON_PO", "high",
                                f"{label} does not correspond to any line of {po.po_number}", evidence=lc.as_dict()))

    # Cumulative PO balance (atomic) -----------------------------------------------------------------
    if any(lc.match in ("unmatched", "ambiguous") for lc in result.lines) or not result.billed_qty_by_item:
        checks.append(issue(STAGE, "PO_BALANCE", "uncertain", "PO_BALANCE_NOT_EVALUATED", "medium",
                            "PO balance not evaluated and nothing reserved: some lines are not reliably matched"))
    else:
        db.commit()  # the allocation runs in its own write-locked transaction
        amount = inv.taxable_value if inv.taxable_value is not None else (inv.subtotal or Z)
        alloc = reserve(po.id, inv.id, result.billed_qty_by_item, amount, qty_tol, rounding, commit=reserve_balance)
        result.allocation = alloc
        checks += _balance_checks(po, alloc, result.billed_qty_by_item, defer_reason)

    kinds = {lc.match for lc in result.lines}
    result.match_type = ("bundled" if "bundled" in kinds else
                         "split" if result.allocation and result.allocation.prior.invoices else "one_to_one")
    confs = [lc.confidence for lc in result.lines if lc.confidence is not None]
    result.mapping_confidence = round(min(confs), 3) if confs else None
    return checks, result


def _validate_bundle(it: InvoiceItem, comps: list[tuple[PoItem, Decimal]], conf: float, method: str, why: str, tol: Decimal) -> LineComparison:
    """Deterministic verification of a proposed bundle mapping — the LLM never has the last word."""
    lc = LineComparison(it.line_no, it.description, "bundled", method, round(conf, 3),
                        [{"po_item_id": p.id, "line_no": p.line_no, "description": p.description, "qty_per_unit": str(q),
                          "po_qty": str(p.quantity), "po_price": str(p.unit_price)} for p, q in comps],
                        it.quantity, it.unit_price)
    expected_unit = sum((p.unit_price * q for p, q in comps), Z)
    lc.po_price = expected_unit
    unnamed = [p.line_no for p, _ in comps if not _keyword_overlap(it.description, p)]
    if unnamed:
        lc.match, lc.note = "ambiguous", f"proposed PO line(s) {unnamed} are not mentioned in the bundle description"
        return lc
    if it.quantity is not None:
        lc.billed_qty_by_item = {p.id: it.quantity * q for p, q in comps}
    lc.note = why
    return lc


def _price_check(checks: list[CheckResult], lc: LineComparison, label: str, tol: Decimal, tol_src: str, bundle: bool = False) -> None:
    if lc.invoice_price is None or lc.po_price is None:
        checks.append(issue(STAGE, "PRICE", "uncertain", "PRICE_NOT_VERIFIABLE", "medium", f"{label}: unit price missing"))
        return
    var = pct_diff(lc.invoice_price, lc.po_price) or Z
    lc.price_variance_pct = var
    what = "bundle price vs sum of component PO prices" if bundle else "unit price vs PO"
    shown = lc.price_text or format_inr(lc.invoice_price)
    if var > tol:
        impact = q2((lc.invoice_price - lc.po_price) * (lc.invoice_qty or Z))
        po_item_ids = [c["po_item_id"] for c in lc.po_lines]
        checks.append(issue(STAGE, "PRICE", "warn", "BUNDLE_PRICE_MISMATCH" if bundle else "PRICE_VARIANCE", "high",
                            f"{label}: {what} {shown} vs {format_inr(lc.po_price)} = +{var}% "
                            f"(tolerance {tol_src}); impact {format_inr(impact)}",
                            expected=lc.po_price, actual=lc.invoice_price,
                            evidence={"variance_pct": str(var), "tolerance_pct": str(tol), "impact": str(impact),
                                      "po_item_ids": po_item_ids, "quantity": _s(lc.invoice_qty),
                                      "invoice_lines": lc.invoice_lines}))
    elif var < 0:
        checks.append(passed(STAGE, "PRICE", f"{label}: {what} {shown} is {abs(var)}% below "
                             f"{format_inr(lc.po_price)} (favourable)", evidence={"invoice_lines": lc.invoice_lines}))
    else:
        checks.append(passed(STAGE, "PRICE", f"{label}: {what} {shown} vs {format_inr(lc.po_price)}"
                             + (f" (+{var}%, within {tol_src})" if var else " — exact"), evidence={"invoice_lines": lc.invoice_lines}))


def _balance_checks(po: PurchaseOrder, a: AllocationOutcome, billed: dict[int, Decimal],
                    defer_reason: str | None = None) -> list[CheckResult]:
    items = {it.id: it for it in po.items}
    prior_txt = (f"{len(a.prior.invoices)} earlier invoice(s) ({', '.join(x['public_id'] for x in a.prior.invoices)}) "
                 f"already use {format_inr(a.prior.value_at_po_price)}" if a.prior.invoices else "no earlier invoices")
    ev = {"po_value": str(a.po_value), "prior_value": str(a.prior.value_at_po_price), "prior_invoices": a.prior.invoices,
          "this_value_at_po_price": str(a.this_value_at_po_price), "remaining_after": str(a.remaining_after),
          "reserved": a.reserved, "allocation_id": a.allocation_id}
    out: list[CheckResult] = []
    for item_id, over in a.excess_qty_by_item.items():
        it = items[item_id]
        prior_q = a.prior.qty_by_item.get(item_id, Z)
        out.append(issue(STAGE, "PO_QUANTITY", "fail", "QTY_OVER_PO", "high",
                         f"PO line {it.line_no} ({it.description[:40]}): billed so far {fmt_num(prior_q)} + this invoice "
                         f"{fmt_num(billed[item_id])} = {fmt_num(prior_q + billed[item_id])} > ordered {fmt_num(it.quantity)} "
                         f"(excess {fmt_num(over)} {it.uom})", expected=it.quantity, actual=prior_q + billed[item_id], evidence=ev))
    if a.excess_value > 0:
        out.append(issue(STAGE, "PO_BALANCE", "fail", "PO_OVERBILLED", "high",
                         f"Over PO by {format_inr(a.excess_value)}: {prior_txt}, this invoice adds {format_inr(a.this_value_at_po_price)} "
                         f"(at PO prices) against PO value {format_inr(a.po_value)} — nothing reserved",
                         expected=a.po_value, actual=a.prior.value_at_po_price + a.this_value_at_po_price, evidence=ev))
    if a.within and not a.reserved:
        out.append(issue(STAGE, "PO_BALANCE", "uncertain", "RESERVATION_DEFERRED", "medium",
                         f"Within PO ({prior_txt}; this invoice {format_inr(a.this_value_at_po_price)} at PO prices would leave "
                         f"{format_inr(a.remaining_after)}) but NOT reserved: {defer_reason or 'reservation deferred'}",
                         evidence=ev))
    if a.reserved:
        out.append(passed(STAGE, "PO_BALANCE", f"Within PO: {prior_txt}; this invoice {format_inr(a.this_value_at_po_price)} at PO "
                          f"prices; remaining after {format_inr(a.remaining_after)} of {format_inr(a.po_value)} — reserved",
                          evidence=ev))
    return out
