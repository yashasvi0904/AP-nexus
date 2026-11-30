"""PO balance allocation — the one place where cumulative billing against a PO is decided.

Race safety: the read of what is already allocated and the insert of this invoice's reservation
happen inside ONE write-locked transaction (SQLite `BEGIN IMMEDIATE`; on PostgreSQL the PO row is
locked with `SELECT … FOR UPDATE`). Two invoices processed at the same moment against the same PO
are therefore serialised: the second one sees the first one's reservation.

Amounts are measured at PO prices (quantity × PO unit price) so that "billing for more than was
ordered" is separated from "billing at a different price" (handled per line as a price variance).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import select

from app.db.session import write_locked_session
from app.models import Invoice, PoAllocation, PoItem, PurchaseOrder
from app.utils.money import q2

ACTIVE = ("reserved", "committed")
Z = Decimal("0")


@dataclass
class PriorUsage:
    invoices: list[dict] = field(default_factory=list)  # [{invoice_id, public_id, amount_at_po_price, status}]
    qty_by_item: dict[int, Decimal] = field(default_factory=dict)
    value_at_po_price: Decimal = Z


@dataclass
class AllocationOutcome:
    reserved: bool
    po_value: Decimal
    prior: PriorUsage
    this_value_at_po_price: Decimal
    this_amount: Decimal
    excess_value: Decimal          # > 0 means billing beyond the PO (quantity-driven)
    excess_qty_by_item: dict[int, Decimal]
    remaining_after: Decimal
    allocation_id: int | None = None
    reason: str = ""
    within: bool = False  # the invoice fits the PO (whether or not it was actually reserved)


def prior_usage(db, po: PurchaseOrder, exclude_invoice_id: int) -> PriorUsage:
    prices = {it.id: it.unit_price for it in po.items}
    usage = PriorUsage()
    rows = db.execute(select(PoAllocation, Invoice.public_id).join(Invoice, Invoice.id == PoAllocation.invoice_id)
                      .where(PoAllocation.po_id == po.id, PoAllocation.status.in_(ACTIVE),
                             PoAllocation.invoice_id != exclude_invoice_id)).all()
    for alloc, public_id in rows:
        value = Z
        for item_id, qty in (alloc.line_quantities or {}).items():
            q = Decimal(qty)
            usage.qty_by_item[int(item_id)] = usage.qty_by_item.get(int(item_id), Z) + q
            value += q * prices.get(int(item_id), Z)
        usage.value_at_po_price += value
        usage.invoices.append({"invoice_id": alloc.invoice_id, "public_id": public_id, "amount_at_po_price": str(q2(value)),
                               "status": alloc.status})
    return usage


def reserve(po_id: int, invoice_id: int, billed_qty_by_item: dict[int, Decimal], invoice_amount: Decimal,
            qty_tolerance_pct: Decimal, value_tolerance_abs: Decimal, *, commit: bool = True) -> AllocationOutcome:
    """Evaluate cumulative billing and, if within the PO, reserve this invoice's share — atomically.

    commit=False evaluates under the same lock but writes nothing (used for probable duplicates, which
    must not hold PO balance while their duplicate status is unresolved)."""
    with write_locked_session() as db:
        po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.id == po_id).with_for_update())
        items = {it.id: it for it in db.scalars(select(PoItem).where(PoItem.po_id == po_id))}
        prior = prior_usage(db, po, exclude_invoice_id=invoice_id)
        this_value = sum((q * items[i].unit_price for i, q in billed_qty_by_item.items()), Z)
        cumulative = prior.value_at_po_price + this_value
        excess_value = q2(cumulative - po.taxable_total)
        excess_qty: dict[int, Decimal] = {}
        for item_id, qty in billed_qty_by_item.items():
            allowed = items[item_id].quantity * (1 + qty_tolerance_pct / 100)
            over = prior.qty_by_item.get(item_id, Z) + qty - allowed
            if over > 0:
                excess_qty[item_id] = over
        within = excess_value <= value_tolerance_abs and not excess_qty
        existing = db.scalar(select(PoAllocation).where(PoAllocation.invoice_id == invoice_id))
        alloc_id = None
        if within and commit:
            if existing is None:
                existing = PoAllocation(po_id=po_id, invoice_id=invoice_id, status="reserved", amount=invoice_amount,
                                        line_quantities={str(k): str(v) for k, v in billed_qty_by_item.items()},
                                        note="Reserved during PO matching; committed on approval, released on rejection")
                db.add(existing)
            else:
                existing.status, existing.amount = "reserved", invoice_amount
                existing.line_quantities = {str(k): str(v) for k, v in billed_qty_by_item.items()}
            db.flush()
            alloc_id = existing.id
        remaining = q2(po.taxable_total - cumulative) if within else q2(po.taxable_total - prior.value_at_po_price)
        reason = ("reserved" if within and commit else "within the PO; reservation deferred" if within else
                  "not reserved: billing would exceed the PO" if excess_value > value_tolerance_abs else
                  "not reserved: quantity would exceed the PO")
        return AllocationOutcome(within and commit, po.taxable_total, prior, q2(this_value), invoice_amount, max(excess_value, Z),
                                 excess_qty, remaining, alloc_id, reason, within)


def release_for_invoices(db, invoice_ids: list[int], note: str) -> int:
    """Release reservations (e.g. when invoices are superseded by a re-process). Returns count released."""
    rows = db.scalars(select(PoAllocation).where(PoAllocation.invoice_id.in_(invoice_ids), PoAllocation.status == "reserved")).all()
    for a in rows:
        a.status, a.note = "released", note
    return len(rows)
