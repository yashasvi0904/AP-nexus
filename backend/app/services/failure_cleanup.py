"""Centralised clean-up after an invoice's processing fails.

Side effects that are committed in their own transactions during processing — PO reservations
(allocation_repo.reserve) and exception-memory uses (memory_usage_repo.claim) — must not outlive a
failed attempt, or they would hold PO balance / cap capacity for an invoice that never completed.

Guarantees:
  * only the given invoices' rows are touched (never another invoice's allocation or usage)
  * idempotent: only ACTIVE uses and RESERVED allocations are released; a second call is a no-op
  * history is kept: rows change status (released) and an audit event records what was released
  * one write-locked transaction; lock order matches the claim path (memory records → usages,
    then allocations) so PostgreSQL cannot deadlock against a concurrent claim
"""
from __future__ import annotations

import logging

from sqlalchemy import select

from app.db.session import write_locked_session
from app.models import ExceptionMemory, ExceptionMemoryUsage, Invoice, InvoiceCheck, PoAllocation
from app.repositories.memory_usage_repo import refresh_counter
from app.services import audit

log = logging.getLogger("apnexus.cleanup")


def release_invoice_effects(invoice_ids: list[int], *, reason: str, actor: str = "system") -> dict[int, dict]:
    if not invoice_ids:
        return {}
    out: dict[int, dict] = {}
    with write_locked_session() as db:
        uses = db.scalars(select(ExceptionMemoryUsage).where(ExceptionMemoryUsage.invoice_id.in_(invoice_ids),
                                                             ExceptionMemoryUsage.status == "active")).all()
        memory_ids = sorted({u.memory_id for u in uses})
        if memory_ids:  # lock order: memory records (by id) before their usages — same as claim()
            db.scalars(select(ExceptionMemory).where(ExceptionMemory.id.in_(memory_ids))
                       .order_by(ExceptionMemory.id).with_for_update()).all()
        for u in uses:
            u.status, u.note = "released", f"processing failed: {reason}"
        allocs = db.scalars(select(PoAllocation).where(PoAllocation.invoice_id.in_(invoice_ids),
                                                       PoAllocation.status == "reserved")).all()
        for a in allocs:
            a.status, a.note = "released", f"processing failed: {reason}"
        # findings marked resolved by a use that no longer exists are open again
        released_keys = {(u.invoice_id, u.memory_id) for u in uses}
        for chk in db.scalars(select(InvoiceCheck).where(InvoiceCheck.invoice_id.in_(invoice_ids),
                                                         InvoiceCheck.resolved_by.like("memory:%"))).all():
            if (chk.invoice_id, int(chk.resolved_by.split(":")[1])) in released_keys:
                chk.resolved_by = None
        db.flush()
        for mid in memory_ids:
            refresh_counter(db, mid)
        for inv_id in invoice_ids:
            n_uses = sum(1 for u in uses if u.invoice_id == inv_id)
            n_alloc = sum(1 for a in allocs if a.invoice_id == inv_id)
            out[inv_id] = {"memory_uses_released": n_uses, "allocations_released": n_alloc}
            if n_uses or n_alloc:  # audit only real changes (repeat calls stay silent)
                inv = db.get(Invoice, inv_id)
                audit.record(db, "invoice_effects_released",
                             f"{inv.public_id if inv else inv_id}: released {n_alloc} PO reservation(s) and {n_uses} "
                             f"exception-memory use(s) after a processing failure ({reason})",
                             invoice_id=inv_id, document_id=inv.document_id if inv else None, actor=actor,
                             data={"reason": reason, **out[inv_id],
                                   "memory_ids": sorted({u.memory_id for u in uses if u.invoice_id == inv_id})})
    log.info("released effects of failed invoices", extra={"data": {"invoices": invoice_ids, "result": out}})
    return out
