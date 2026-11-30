"""Stage 11 — goods receipt (GRN) matching: billed vs received, cumulative across invoices and receipts.

Third leg of the three-way match. Uses *accepted* quantities (received minus rejected at inspection)
summed over every GRN of the PO, and compares them with everything billed so far — earlier invoices'
reservations plus this invoice. Billing for goods not yet received → review (await GRN), not rejection.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import GoodsReceipt, PurchaseOrder
from app.repositories.allocation_repo import prior_usage
from app.services.checks import CheckResult, issue, passed
from app.utils.money import fmt_num

STAGE = "grn_match"
Z = Decimal("0")


def check_receipts(db: Session, po: PurchaseOrder, invoice_id: int, billed: dict[int, Decimal], *, qty_tol: Decimal,
                   bill_only_received: bool) -> tuple[list[CheckResult], dict]:
    grns = list(db.scalars(select(GoodsReceipt).where(GoodsReceipt.po_id == po.id, GoodsReceipt.status != "rejected")
                           .order_by(GoodsReceipt.receipt_date)))
    accepted: dict[int, Decimal] = {}
    for g in grns:
        for gi in g.items:
            accepted[gi.po_item_id] = accepted.get(gi.po_item_id, Z) + gi.accepted_qty
    info = {"grn_ids": [g.id for g in grns], "grn_numbers": [g.grn_number for g in grns],
            "accepted_by_item": {str(k): str(v) for k, v in accepted.items()}}
    if not grns:
        return [issue(STAGE, "GRN_EXISTS", "fail", "GRN_NOT_FOUND", "high",
                      f"No goods receipt recorded against {po.po_number} — nothing confirmed as delivered yet; await GRN",
                      evidence=info)], info
    checks = [passed(STAGE, "GRN_EXISTS", f"{len(grns)} receipt(s): " + ", ".join(
        f"{g.grn_number} ({g.receipt_date:%d %b})" for g in grns), evidence=info)]
    prior = prior_usage(db, po, exclude_invoice_id=invoice_id)
    items = {it.id: it for it in po.items}
    for item_id, qty in sorted(billed.items(), key=lambda kv: items[kv[0]].line_no):
        it = items[item_id]
        got = accepted.get(item_id, Z)
        before = prior.qty_by_item.get(item_id, Z)
        total = before + qty
        allowed = got * (1 + qty_tol / 100)
        label = f"PO line {it.line_no} ({it.description[:40]})"
        detail = (f"billed {fmt_num(before)} earlier + {fmt_num(qty)} now = {fmt_num(total)} vs "
                  f"received {fmt_num(got)} {it.uom}")
        if total > allowed and bill_only_received:
            checks.append(issue(STAGE, "RECEIVED_QUANTITY", "fail", "QTY_OVER_RECEIVED", "high",
                                f"{label}: {detail} — {fmt_num(total - got)} not yet received",
                                expected=got, actual=total, evidence={"po_item_id": item_id, "billed_before": str(before),
                                                                      "billed_now": str(qty), "received": str(got)}))
        else:
            checks.append(passed(STAGE, "RECEIVED_QUANTITY", f"{label}: {detail}"))
    return checks, info
