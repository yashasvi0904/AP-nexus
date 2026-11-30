"""Regression tests: split invoice lines (Task 1), line discounts (Task 2), EC-4 demo history (Task 3),
probable-duplicate reservation policy (Task 4)."""
from __future__ import annotations

from decimal import Decimal as D

import pytest
from sqlalchemy import func, select

from app.core.config import get_settings
from app.models import AuditLog, Invoice, InvoiceCheck, InvoiceDocument, InvoiceItem, PoAllocation
from app.rules.financial_rules import check_arithmetic
from app.seed.demo_history import seed_ec4_history
from app.services.extraction_service import _lines_from_llm
from app.services.facts import LineFacts
from app.services.po_matching import match_po
from app.utils.discounts import effective_unit_price, parse_discount
from tests.conftest import ADMIN, CLERK, sample
from tests.test_compliance import facts
from tests.test_reconciliation import KW, _persist, _transient_invoice, _vendor_id

REVIEWER = {"X-User-Token": "dev-reviewer-token"}
PAPER = "A4 Copier Paper 75 GSM (500 sheets/ream)"


def _f(checks):
    return {c.finding for c in checks if c.finding and c.result != "pass"}


def _run(db, lines, po="PO-2026-0101", vendor="V001", taxable=None):
    v = _vendor_id(db, vendor)
    total = taxable if taxable is not None else sum((D(x.get("line_total") or "0") for x in lines), D("0"))
    inv = _persist(db, _transient_invoice(po, lines, v, taxable_value=total))
    return match_po(db, inv, v, router=None, **KW)


def _line(desc, qty, price, uom="REAM", **kw):
    total = kw.pop("line_total", None) or str(D(qty) * D(price))
    return dict(description=desc, quantity=D(qty), unit_price=D(price), uom=uom, line_total=D(total), **kw)


# ============================================================ Task 1 — split lines (many-to-one)
def test_120_plus_80_reams_aggregate_to_200(db):
    checks, res = _run(db, [_line(PAPER, "120", "245"), _line(PAPER, "80", "245")])
    assert _f(checks) == set()
    lc = next(x for x in res.lines if x.aggregated)
    assert lc.invoice_qty == D("200") and lc.method == "split_line_aggregate"
    assert [r["line_no"] for r in lc.invoice_lines] == [1, 2] and [r["quantity"] for r in lc.invoice_lines] == ["120", "80"]
    assert res.allocation.reserved and list(res.billed_qty_by_item.values()) == [D("200")]
    po_item_id = next(iter(res.billed_qty_by_item))
    linked = db.scalars(select(InvoiceItem).where(InvoiceItem.matched_po_item_id == po_item_id)).all()
    assert sorted(i.quantity for i in linked) == [D("80"), D("120")]  # both original lines kept and linked to the PO line


def test_split_lines_with_different_prices(db):
    checks, _ = _run(db, [_line(PAPER, "120", "245"), _line(PAPER, "80", "250")])
    var = [c for c in checks if c.finding == "PRICE_VARIANCE"]
    assert var and "Line 2" in var[0].message and "+2.04%" in var[0].message  # not hidden by the cheaper line
    checks, _ = _run(db, [_line(PAPER, "120", "245"), _line(PAPER, "80", "246")])
    assert "PRICE_VARIANCE" not in _f(checks)  # aggregate +0.16% and each line within 2%


def test_split_lines_with_different_units_are_not_combined(db):
    checks, res = _run(db, [_line(PAPER, "120", "245", "REAM"), _line(PAPER, "80", "245", "BOX")])
    assert {"LINE_MATCH_AMBIGUOUS", "PO_BALANCE_NOT_EVALUATED"} <= _f(checks)
    assert "units of measurement differ" in next(c for c in checks if c.finding == "LINE_MATCH_AMBIGUOUS").message
    assert res.allocation is None
    checks, _ = _run(db, [_line(PAPER, "120", "245", "REAMS"), _line(PAPER, "80", "245", "Ream")])
    assert _f(checks) == set()  # unit synonyms normalise


def test_similar_but_distinct_products_not_aggregated(db):
    i5 = "Laptop 14in, Core i5, 16GB RAM, 512GB SSD"
    i7 = "Laptop 14in, Core i7, 16GB RAM, 512GB SSD"
    checks, res = _run(db, [_line(i5, "3", "62000", "NOS"), _line(i7, "2", "62000", "NOS")], po="PO-2026-0302", vendor="V002")
    amb = next(c for c in checks if c.finding == "LINE_MATCH_AMBIGUOUS")
    assert "Line 2" in amb.message and "similar but distinct" in amb.message
    assert res.allocation is None and not any(x.aggregated for x in res.lines)


# ============================================================ Task 2 — line discounts
@pytest.mark.parametrize("disc,expected_text", [
    ({"discount_per_unit": D("5")}, "less ₹5.00/unit = ₹245.00"),
    ({"discount_pct": D("2")}, "less 2% = ₹245.00"),
])
def test_discounted_price_matches_po(db, disc, expected_text):
    checks, _ = _run(db, [_line(PAPER, "200", "250", line_total="49000", **disc)])
    assert "PRICE_VARIANCE" not in _f(checks)
    price = next(c for c in checks if c.code == "PRICE")
    assert expected_text in price.message and "exact" in price.message
    rec = price.evidence["invoice_lines"][0]
    assert rec["printed_unit_price"] == "250" and rec["effective_unit_price"] == "245.00"  # both kept for audit


def test_line_level_discount_over_quantity(db):
    checks, _ = _run(db, [_line(PAPER, "200", "250", line_total="49000", discount=D("1000"))])
    assert "PRICE_VARIANCE" not in _f(checks)
    lf = LineFacts(1, PAPER, "4802", D("200"), "REAM", D("250"), None, D("49000"), discount_amount=D("1000"))
    f = facts(lines=[lf], taxable_value=D("49000"), cgst=D("4410"), sgst=D("4410"), grand_total=D("57820"))
    assert _f(check_arithmetic(f, D("1"))) == set()


def test_no_discount_printed_price_is_compared(db):
    checks, _ = _run(db, [_line(PAPER, "200", "250")])
    assert "+2.04%" in next(c for c in checks if c.finding == "PRICE_VARIANCE").message


def test_tax_and_discount_not_applied_twice():
    lines = [LineFacts(1, PAPER, "4802", D("200"), "REAM", D("250"), None, D("49000"), discount_amount=D("1000")),
             LineFacts(2, "Box File", "4820", D("50"), "PACK", D("320"), None, D("16000")),
             LineFacts(3, "Marker", "9608", D("30"), "BOX", D("210"), None, D("6300"))]
    # header "Discount 1,000" only summarises the line discount; taxable value and tax are on the net 71,300
    f = facts(lines=lines, discount=D("1000"), taxable_value=D("71300"), cgst=D("6417"), sgst=D("6417"), grand_total=D("84134"))
    checks = check_arithmetic(f, D("1"))
    assert _f(checks) == set()
    assert "not deducted again" in next(c for c in checks if c.code == "DISCOUNT").message
    # a genuine invoice-level discount (no line discounts) IS deducted, exactly once
    plain = [LineFacts(1, PAPER, "4802", D("200"), "REAM", D("245"), None, D("49000")), lines[1], lines[2]]
    f2 = facts(lines=plain, discount=D("1300"), taxable_value=D("70000"), cgst=D("6300"), sgst=D("6300"), grand_total=D("82600"))
    assert _f(check_arithmetic(f2, D("1"))) == set()


def test_discount_parsing_and_precision():
    assert (parse_discount("10%").kind, parse_discount("Rs 5/unit").kind, parse_discount("1,000.00").kind) == ("pct", "per_unit", "amount")
    e = effective_unit_price(D("3"), D("100"), discount_amount=D("10"))
    assert e.net_line_total == D("290.00") and e.effective_unit_price == D("96.6667")  # no paise drift


def test_llm_line_discount_is_parsed_and_checked():
    from app.services.text_layout import TextItem

    items = [TextItem(f"{PAPER} 4802 200 REAM 250.00 Rs 5/unit 49,000.00", (0, 0, 500, 10), 1.0)]
    out = _lines_from_llm([{"description": PAPER, "hsn_sac": "4802", "quantity": "200", "uom": "REAM", "unit_price": "250",
                            "discount": "Rs 5/unit", "line_total": "49000", "item_code": None, "gst_rate": None,
                            "evidence": None}], "".join(PAPER.lower().split()) + "49,000.00", items, 1.0, [])
    assert out[0].discount_per_unit == "5" and out[0].confidence >= 0.9  # arithmetic consistent after discount


# ============================================================ Task 3 — EC-4 demo history
def test_demo_history_is_idempotent_and_marked(client, db):
    first = seed_ec4_history(get_settings())
    assert [r["action"] for r in first["results"]] == ["processed", "processed"]
    assert [D(r["allocation"]["amount"]) for r in first["results"]] == [D("40000"), D("35000")]
    again = seed_ec4_history(get_settings())
    assert all(r["action"].startswith("skipped") for r in again["results"])
    db.rollback()
    assert db.scalar(select(func.count()).select_from(Invoice)) == 2
    assert db.scalar(select(func.count()).select_from(PoAllocation)) == 2
    assert set(db.scalars(select(InvoiceDocument.source))) == {"demo"}
    assert all(i["is_demo"] for i in client.get("/api/invoices").json()["items"])
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.event_type == "demo_history_seeded")) == 2
    # then invoice 3 shows the cumulative overbilling
    body = client.post("/api/invoices/upload", files={"file": ("inv3.pdf", sample("EC4_indus_inv3_IPI-0502.pdf"))}).json()
    inv3 = client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()["invoices"][0]
    assert "PO_OVERBILLED" in inv3["decision_codes"]
    assert not any(i["is_demo"] for i in client.get("/api/invoices").json()["items"] if i["id"] == inv3["id"])


def test_demo_history_api_permissions_and_prod_guard(client, monkeypatch):
    assert client.post("/api/demo/seed-history", headers=CLERK).status_code == 403
    assert client.post("/api/demo/seed-history", headers=ADMIN).status_code == 200
    s = get_settings()
    monkeypatch.setattr(s, "environment", "prod")
    with pytest.raises(PermissionError):
        seed_ec4_history(s)


# ============================================================ Task 4 — probable duplicate reservation policy
def _upload(client, name):
    body = client.post("/api/invoices/upload", files={"file": (name, sample(name))}).json()
    return client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()["invoices"][0]


def test_probable_duplicate_holds_no_balance_until_cleared(client, db):
    inv1 = _upload(client, "EC4_indus_inv1_IPI-0411.pdf")
    reissue = _upload(client, "EC3c_indus_reissued_IPI-0412.pdf")
    assert reissue["status"] == "PENDING"
    assert {"DUPLICATE_PROBABLE", "RESERVATION_DEFERRED"} <= set(reissue["decision_codes"])
    assert db.scalar(select(PoAllocation).where(PoAllocation.invoice_id == reissue["id"])) is None
    deferred = db.scalar(select(InvoiceCheck).where(InvoiceCheck.invoice_id == reissue["id"],
                                                    InvoiceCheck.finding_code == "RESERVATION_DEFERRED"))
    assert "₹20,000.00" in deferred.message and "NOT reserved" in deferred.message  # would fit, but deferred

    assert client.post(f"/api/invoices/{reissue['id']}/confirm-not-duplicate", json={"reason": "different delivery"},
                       headers=CLERK).status_code == 403
    r = client.post(f"/api/invoices/{reissue['id']}/confirm-not-duplicate",
                    json={"reason": "Vendor confirmed a second, separate delivery"}, headers=REVIEWER)
    assert r.status_code == 200
    out = r.json()
    assert out["allocation"]["reserved"] is True and out["status"] == "APPROVED"  # nothing else open → engine approves
    assert "DUPLICATE_PROBABLE" not in out["decision_codes"] and "RESERVATION_DEFERRED" not in out["decision_codes"]
    db.rollback()
    assert db.scalar(select(PoAllocation).where(PoAllocation.invoice_id == reissue["id"])).status == "committed"
    assert db.scalar(select(AuditLog).where(AuditLog.event_type == "duplicate_cleared", AuditLog.invoice_id == reissue["id"]))
    assert client.post(f"/api/invoices/{reissue['id']}/confirm-not-duplicate", json={"reason": "again please"},
                       headers=REVIEWER).status_code == 409  # already cleared (and approved)


def test_clearing_a_duplicate_that_no_longer_fits_the_po(client, db):
    _upload(client, "H1_sahyadri_SOS-1142.pdf")  # uses the whole PO-2026-0101
    reissue = _upload(client, "EC3b_sahyadri_SOS-1143.pdf")
    out = client.post(f"/api/invoices/{reissue['id']}/confirm-not-duplicate", json={"reason": "vendor says separate order"},
                      headers=REVIEWER).json()
    assert out["allocation"]["reserved"] is False and "PO_OVERBILLED" in out["decision_codes"] and out["status"] == "PENDING"
