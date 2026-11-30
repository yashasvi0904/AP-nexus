"""Check results — the evidence rows every validation stage produces.

A check has a `code` (what was checked) and, when it doesn't pass, a `finding` (what was found).
The decision engine acts only on findings + severities; explanations are built from the messages.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.models import InvoiceCheck

SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}


@dataclass
class CheckResult:
    stage: str
    code: str
    result: str  # pass | fail | warn | uncertain | skipped
    message: str
    severity: str = "info"
    finding: str | None = None
    expected: Any = None
    actual: Any = None
    evidence: dict[str, Any] = field(default_factory=dict)
    resolved_by: str | None = None
    row_id: int | None = None  # id of the persisted invoice_checks row (set by persist)

    @property
    def ok(self) -> bool:
        return self.result == "pass"


def passed(stage: str, code: str, message: str, **kw) -> CheckResult:
    return CheckResult(stage, code, "pass", message, **kw)


def issue(stage: str, code: str, result: str, finding: str, severity: str, message: str, **kw) -> CheckResult:
    return CheckResult(stage, code, result, message, severity=severity, finding=finding, **kw)


def persist(db: Session, invoice_id: int, checks: list[CheckResult], run_no: int = 1) -> None:
    rows = []
    for c in checks:
        row = InvoiceCheck(invoice_id=invoice_id, run_no=run_no, stage=c.stage, check_code=c.code, finding_code=c.finding,
                           result=c.result, severity=c.severity, message=c.message, expected=_jsonable(c.expected),
                           actual=_jsonable(c.actual), evidence=_jsonable(c.evidence) or None, resolved_by=c.resolved_by)
        db.add(row)
        rows.append((c, row))
    db.flush()
    for c, row in rows:
        c.row_id = row.id


def stage_status(checks: list[CheckResult]) -> str:
    if any(c.result == "fail" for c in checks):
        return "failed"
    if any(c.result in ("warn", "uncertain") for c in checks):
        return "warning"
    return "passed"


def findings(checks: list[CheckResult]) -> list[str]:
    """Open findings: not passed and not resolved (e.g. by exception memory)."""
    return [c.finding for c in checks if c.finding and c.result != "pass" and not c.resolved_by]


def _jsonable(v: Any) -> Any:
    from datetime import date, datetime
    from decimal import Decimal

    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v
