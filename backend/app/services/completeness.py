"""Stage 5 — completeness gate (EC-1 / EC-2).

No PO/GRN matching is attempted on an invoice whose critical fields are missing or unreliable:
matching on guessed data is how wrong payments happen. The gate distinguishes
  * absent     — the vendor didn't print it  → ask the vendor for it
  * unreadable — printed but not legible     → ask for a clearer copy
  * low confidence / invalid                 → a human checks the value against the original
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.schemas.extraction import FIELD_LABELS, ExtractedInvoice


@dataclass
class GateIssue:
    field: str
    label: str
    problem: str  # missing | unreadable | low_confidence | invalid | ungrounded
    confidence: float
    message: str


@dataclass
class GateResult:
    passed: bool
    codes: list[str] = field(default_factory=list)
    issues: list[GateIssue] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def summary(self) -> str:
        if self.passed:
            return "All critical fields present and reliable" + (f" ({len(self.warnings)} warning(s))" if self.warnings else "")
        return "; ".join(i.message for i in self.issues)


def evaluate(inv: ExtractedInvoice, *, critical_fields: list[str], critical_min: float, field_min: float) -> GateResult:
    res = GateResult(passed=True)
    for name in critical_fields:
        fv = inv.fields.get(name)
        label = FIELD_LABELS.get(name, name)
        if fv is None or fv.status == "absent":
            res.issues.append(GateIssue(name, label, "missing", 0.0, f"{label} is not on the invoice"))
        elif fv.status == "unreadable":
            res.issues.append(GateIssue(name, label, "unreadable", 0.0, f"{label} is printed but could not be read"))
        elif fv.status in ("invalid", "ungrounded"):
            res.issues.append(GateIssue(name, label, fv.status, 0.0, f"{label} could not be extracted reliably ({fv.status})"))
        elif fv.confidence < critical_min:
            res.issues.append(GateIssue(name, label, "low_confidence", fv.confidence,
                                        f"{label} '{fv.value}' read with low confidence ({fv.confidence:.2f} < {critical_min:.2f})"))
    problems = {i.problem for i in res.issues}
    if problems & {"missing"}:
        res.codes.append("MISSING_CRITICAL_FIELDS")
    if problems & {"unreadable", "invalid", "ungrounded"}:
        res.codes.append("UNREADABLE_FIELDS")
    if problems & {"low_confidence"}:
        res.codes.append("LOW_CONFIDENCE")
    res.passed = not res.issues

    # Non-critical observations (do not stop the pipeline, but are surfaced)
    po = inv.fields.get("po_number")
    if po is None or po.status != "found":
        res.warnings.append("No PO reference on the invoice — PO must be identified from the vendor's open POs.")
    if not inv.line_items:
        res.warnings.append("No line items could be extracted — line-level matching will not be possible.")
    for name, fv in inv.fields.items():
        if name not in critical_fields and fv.status == "found" and fv.confidence < field_min:
            res.warnings.append(f"{FIELD_LABELS.get(name, name)} has low confidence ({fv.confidence:.2f}).")
    return res
