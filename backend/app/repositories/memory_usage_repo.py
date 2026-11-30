"""Exception-memory usage ledger: caps, counters and concurrency.

* A use is claimed inside ONE write-locked transaction (SQLite BEGIN IMMEDIATE; PostgreSQL row lock on
  the memory record): the record is re-checked as active, cap utilisation is read from the ledger, the
  new use is checked against both caps and written — so two invoices can never jointly exceed a cap.
* `times_used` is recomputed by a single SQL statement from ACTIVE ledger rows (distinct invoices),
  never incremented in Python — no lost updates, and retries/superseded runs never inflate it.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.db.session import write_locked_session
from app.models import ExceptionMemory, ExceptionMemoryUsage
from app.utils.money import fmt_num, format_inr, q2

Z = Decimal("0")


@dataclass
class UsageTotals:
    invoices: int
    quantity: Decimal
    variance_value: Decimal


def totals(db: Session, memory_id: int, exclude_invoice_id: int | None = None) -> UsageTotals:
    rows = db.scalars(select(ExceptionMemoryUsage).where(ExceptionMemoryUsage.memory_id == memory_id,
                                                         ExceptionMemoryUsage.status == "active")).all()
    rows = [r for r in rows if r.invoice_id != exclude_invoice_id]
    return UsageTotals(len({r.invoice_id for r in rows}), sum((r.quantity for r in rows), Z),
                       sum((r.variance_value for r in rows), Z))


def refresh_counter(db: Session, memory_id: int) -> None:
    """Atomic: times_used := number of distinct invoices with an ACTIVE use of this record."""
    db.execute(text("UPDATE exception_memory SET times_used = (SELECT COUNT(DISTINCT invoice_id) FROM exception_memory_usages "
                    "WHERE memory_id = :m AND status = 'active') WHERE id = :m"), {"m": memory_id})


def cap_problems(m: ExceptionMemory, used: UsageTotals, add_qty: Decimal, add_value: Decimal) -> list[str]:
    out = []
    if m.max_quantity is not None and used.quantity + add_qty > m.max_quantity:
        out.append(f"quantity cap: {fmt_num(used.quantity)} of {fmt_num(m.max_quantity)} units already covered, "
                   f"this invoice needs {fmt_num(add_qty)}" + (" — cap exhausted" if used.quantity >= m.max_quantity else ""))
    if m.max_variance_value is not None and used.variance_value + add_value > m.max_variance_value:
        out.append(f"value cap: {format_inr(used.variance_value)} of {format_inr(m.max_variance_value)} price-variance already "
                   f"covered, this invoice adds {format_inr(add_value)}"
                   + (" — cap exhausted" if used.variance_value >= m.max_variance_value else ""))
    return out


@dataclass
class ClaimOutcome:
    ok: bool
    reason: str
    usage_id: int | None = None
    after: UsageTotals | None = None


def claim(memory_id: int, invoice_id: int, check_id: int | None, po_item_id: int, quantity: Decimal,
          unit_price: Decimal, po_unit_price: Decimal) -> ClaimOutcome:
    """Atomically verify (active, caps) and record one use. Idempotent per (record, invoice, item)."""
    variance = q2(max(unit_price - po_unit_price, Z) * quantity)
    with write_locked_session() as db:
        m = db.scalar(select(ExceptionMemory).where(ExceptionMemory.id == memory_id).with_for_update())
        if m is None or m.status != "active":
            return ClaimOutcome(False, "record was revoked before it could be applied")
        used = totals(db, memory_id, exclude_invoice_id=invoice_id)
        problems = cap_problems(m, used, quantity, variance)
        if problems:
            return ClaimOutcome(False, "; ".join(problems))
        # A different record previously resolving the same invoice line is replaced, not double-counted.
        replaced = db.scalars(select(ExceptionMemoryUsage).where(
            ExceptionMemoryUsage.invoice_id == invoice_id, ExceptionMemoryUsage.po_item_id == po_item_id,
            ExceptionMemoryUsage.status == "active", ExceptionMemoryUsage.memory_id != memory_id)).all()
        for r in replaced:
            r.status, r.note = "replaced", f"replaced by EXM-{memory_id:04d}"
        row = db.scalar(select(ExceptionMemoryUsage).where(ExceptionMemoryUsage.memory_id == memory_id,
                                                           ExceptionMemoryUsage.invoice_id == invoice_id,
                                                           ExceptionMemoryUsage.po_item_id == po_item_id))
        if row is None:
            row = ExceptionMemoryUsage(memory_id=memory_id, invoice_id=invoice_id, po_item_id=po_item_id)
            db.add(row)
        row.check_id, row.quantity, row.unit_price, row.po_unit_price = check_id, quantity, unit_price, po_unit_price
        row.variance_value, row.status, row.note = variance, "active", None
        m.last_used_at = utcnow()
        db.flush()
        refresh_counter(db, memory_id)
        for mid in {r.memory_id for r in replaced}:
            refresh_counter(db, mid)
        return ClaimOutcome(True, "claimed", row.id, totals(db, memory_id))


def release_for_invoices(db: Session, invoice_ids: list[int], status: str, note: str) -> set[int]:
    """Release active uses of these invoices (e.g. superseded by re-processing). Returns affected record ids."""
    rows = db.scalars(select(ExceptionMemoryUsage).where(ExceptionMemoryUsage.invoice_id.in_(invoice_ids),
                                                         ExceptionMemoryUsage.status == "active")).all()
    for r in rows:
        r.status, r.note = status, note
    db.flush()
    affected = {r.memory_id for r in rows}
    for mid in affected:
        refresh_counter(db, mid)
    return affected


def utilisation(db: Session, m: ExceptionMemory) -> dict:
    t = totals(db, m.id)
    return {"invoices": t.invoices, "covered_quantity": str(t.quantity), "covered_variance_value": str(t.variance_value),
            "max_quantity": str(m.max_quantity) if m.max_quantity is not None else None,
            "max_variance_value": str(m.max_variance_value) if m.max_variance_value is not None else None,
            "quantity_remaining": str(m.max_quantity - t.quantity) if m.max_quantity is not None else None,
            "value_remaining": str(m.max_variance_value - t.variance_value) if m.max_variance_value is not None else None,
            "history_rows": db.scalar(select(func.count()).select_from(ExceptionMemoryUsage)
                                      .where(ExceptionMemoryUsage.memory_id == m.id))}
