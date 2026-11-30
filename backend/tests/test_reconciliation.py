"""Phase 4: PO identification, line matching, bundles, price tolerance, cumulative PO balance, GRN (EC-4, EC-5)."""
from __future__ import annotations

import threading
from decimal import Decimal as D

import pytest
from sqlalchemy import select

from app.llm.router import AllProvidersFailed
from app.models import Invoice, InvoiceItem, PoAllocation, PoItem, PurchaseOrder, ReconciliationResult, Vendor
from app.repositories.allocation_repo import reserve
from app.services.po_matching import _bundle_offline, _price_check, _validate_bundle, identify_po, line_score, match_po
from tests.conftest import sample

KW = dict(price_tol=D("2"), qty_tol=D("0"), rounding=D("1"), min_score=0.6, allow_implied=True, review_bundles=False)


def _up(client, name):
    body = client.post("/api/invoices/upload", files={"file": (name, sample(name))}).json()
    return client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()["invoices"][0]


def _po(db, number):
    return db.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number == number))


def _vendor_id(db, code):
    return db.scalar(select(Vendor.id).where(Vendor.vendor_code == code))


def _findings(checks):
    return {c.finding for c in checks if c.finding and c.result != "pass"}


def _transient_invoice(po_number, items, vendor_id=None, **kw):
    inv = Invoice(id=999_000, public_id="APN-T", document_id=1, po_number=po_number, vendor_id=vendor_id, status="PROCESSING", **kw)
    inv.items = [InvoiceItem(id=990_000 + n, line_no=n, **it) for n, it in enumerate(items, 1)]
    return inv


# ------------------------------------------------------------------ line matching
def test_line_score_handles_ocr_spacing_and_item_codes(db):
    po = _po(db, "PO-2026-0101")
    paper = next(i for i in po.items if i.line_no == 1)
    assert line_score(InvoiceItem(description="A4CopierPaper75GSM(500 sheets/ream)", hsn_sac="4802"), paper)[0] >= 0.85
    kit = next(i for i in _po(db, "PO-2026-0601").items if i.line_no == 1)
    assert line_score(InvoiceItem(description="Pump kit HPK-200 (service)"), kit) == (0.97, "item_code_in_description")
    assert line_score(InvoiceItem(description="HPK-200 Hydraulic Pump Service Kit"), kit) == (1.0, "description")
    assert line_score(InvoiceItem(description="Ergonomic Office Chair"), paper)[0] < 0.6


# ------------------------------------------------------------------ PO identification
def test_po_header_problems(db):
    sahyadri = _vendor_id(db, "V001")
    item = [dict(description="A4 Copier Paper 75 GSM", quantity=D("1"), unit_price=D("245"))]
    for ref, finding in [("PO-2026-9999", "PO_NOT_FOUND"), ("PO-2026-0302", "PO_VENDOR_MISMATCH")]:
        checks, res = match_po(db, _transient_invoice(ref, item, sahyadri), sahyadri, router=None, **KW)
        assert finding in _findings(checks)
    vindhya = _vendor_id(db, "V008")
    checks, _ = match_po(db, _transient_invoice("PO-2026-0455", item, vindhya), vindhya, router=None, **KW)
    assert "PO_CLOSED" in _findings(checks)


def test_implied_po_only_when_unique_and_flagged(db):
    nilgiri = _vendor_id(db, "V005")
    inv = _transient_invoice(None, [dict(description="Housekeeping services - November 2026", quantity=D("1"), unit_price=D("120000"))], nilgiri)
    po, how, checks = identify_po(db, inv, nilgiri, allow_implied=True, min_score=0.6)
    assert po.po_number == "PO-2026-0901" and how == "implied" and _findings(checks) == {"PO_REFERENCE_IMPLIED"}
    po, how, checks = identify_po(db, inv, nilgiri, allow_implied=False, min_score=0.6)
    assert po is None and _findings(checks) == {"PO_REFERENCE_MISSING"}


# ------------------------------------------------------------------ bundles
def _items(db, number):
    return sorted(_po(db, number).items, key=lambda i: i.line_no)


def test_offline_bundle_proposal_is_unique_subset(db):
    line = InvoiceItem(id=1, line_no=1, description="IT Equipment Package (Laptop + 27in Monitor + USB-C Dock)", quantity=D("5"), unit_price=D("80000"))
    comps, why = _bundle_offline(line, _items(db, "PO-2026-0302"), D("2"))
    assert [p.line_no for p, _ in comps] == [1, 2, 3] and "unique" in why


def test_offline_bundle_ambiguous_when_two_combinations_fit():
    cands = [PoItem(id=i, line_no=i, description=d, quantity=D("5"), unit_price=D(p)) for i, d, p in
             [(1, "Laptop basic", "50000"), (2, "Laptop pro", "60000"), (3, "Monitor 24", "20000"), (4, "Monitor 27", "10000")]]
    line = InvoiceItem(id=9, line_no=1, description="Laptop + Monitor combo", quantity=D("1"), unit_price=D("70000"))
    comps, why = _bundle_offline(line, cands, D("2"))
    assert comps is None and "ambiguous" in why


class FakeRouter:
    enabled = True

    def __init__(self, data=None, fail=False):
        self.data, self.fail = data, fail

    def complete_json(self, **kw):
        if self.fail:
            raise AllProvidersFailed([{"provider": "groq/x", "outcome": "rate limited (429) → next provider"}])
        return type("R", (), {"data": self.data, "attempts": [{"provider": "fake/llm", "outcome": "ok"}]})()


def _persist(db, inv):
    from app.models import InvoiceDocument

    doc = InvoiceDocument(original_filename="t.pdf", safe_filename="t.pdf", sha256="t" * 64, file_size=1, validation_status="accepted")
    db.add(doc)
    db.flush()
    inv.id, inv.document_id, inv.public_id = None, doc.id, f"APN-T-{doc.id}"
    inv.pipeline, inv.decision_codes = [], []
    for it in inv.items:
        it.id = None
    db.add(inv)
    db.flush()
    return inv


def _bundle_invoice(db, unit_price="80000"):
    return _persist(db, _transient_invoice("PO-2026-0302", [dict(description="IT Equipment Package (Laptop + 27in Monitor + USB-C Dock)",
                                                    hsn_sac="8471", quantity=D("5"), unit_price=D(unit_price),
                                                    line_total=D(unit_price) * 5)], _vendor_id(db, "V002"), taxable_value=D(unit_price) * 5))


def _bundle_lc(checks, res):
    return res.lines[0]


def test_llm_bundle_mapping_is_verified_deterministically(db):
    good = {"components": [{"po_line_no": n, "quantity_per_unit": "1", "reason": r} for n, r in ((1, "laptop"), (2, "monitor"), (3, "dock"))],
            "confidence": 0.93, "ambiguous": False, "explanation": "package lists laptop, monitor and dock"}
    checks, res = match_po(db, _bundle_invoice(db), _vendor_id(db, "V002"), router=FakeRouter(good), **KW)
    lc = res.lines[0]
    assert lc.match == "bundled" and lc.method == "bundle:llm" and lc.po_price == D("80000")
    assert {str(v) for v in lc.billed_qty_by_item.values()} == {"5"}
    assert _findings(checks) == set() and res.allocation.reserved
    db.rollback()


def test_llm_bundle_with_unmentioned_component_or_ambiguity_goes_to_review(db):
    wrong = {"components": [{"po_line_no": 1, "quantity_per_unit": "1", "reason": "x"}, {"po_line_no": 2, "quantity_per_unit": "1", "reason": "y"}],
             "confidence": 0.9, "ambiguous": False, "explanation": ""}
    inv = _persist(db, _transient_invoice("PO-2026-0302", [dict(description="IT Equipment Package (Laptop + USB-C Dock)", quantity=D("5"),
                                                   unit_price=D("68500"))], _vendor_id(db, "V002")))
    checks, res = match_po(db, inv, _vendor_id(db, "V002"), router=FakeRouter(wrong), **KW)
    assert res.lines[0].match == "ambiguous" and "BUNDLE_MAPPING_AMBIGUOUS" in _findings(checks)
    assert res.allocation is None  # nothing reserved on an unreliable mapping
    unsure = {"components": [], "confidence": 0.4, "ambiguous": True, "explanation": "cannot tell which monitor"}
    checks, res = match_po(db, _bundle_invoice(db), _vendor_id(db, "V002"), router=FakeRouter(unsure), **KW)
    assert res.lines[0].match == "ambiguous"  # LLM said ambiguous → no silent offline override
    db.rollback()


def test_llm_unavailable_falls_back_to_offline_bundle(db):
    checks, res = match_po(db, _bundle_invoice(db), _vendor_id(db, "V002"), router=FakeRouter(fail=True), **KW)
    assert res.lines[0].match == "bundled" and res.lines[0].method == "bundle:subset_sum"
    db.rollback()


def test_bundle_price_mismatch(db):
    checks, res = match_po(db, _bundle_invoice(db, "85000"), _vendor_id(db, "V002"), router=None, **KW)
    # 85,000 vs component sum 80,000 = +6.25%: offline subset-sum finds no fit → ambiguous; with an LLM mapping → price mismatch
    assert "BUNDLE_MAPPING_AMBIGUOUS" in _findings(checks)
    good = {"components": [{"po_line_no": n, "quantity_per_unit": "1", "reason": "r"} for n in (1, 2, 3)],
            "confidence": 0.95, "ambiguous": False, "explanation": "ok"}
    checks, res = match_po(db, _bundle_invoice(db, "85000"), _vendor_id(db, "V002"), router=FakeRouter(good), **KW)
    m = next(c for c in checks if c.finding == "BUNDLE_PRICE_MISMATCH")
    assert "+6.25%" in m.message
    db.rollback()


# ------------------------------------------------------------------ allocation & concurrency
def test_concurrent_reservations_cannot_overallocate(db):
    po = _po(db, "PO-2026-0501")
    item = po.items[0]
    ids = []
    for n in range(2):
        inv = Invoice(public_id=f"APN-RACE-{n}", document_id=None, status="PROCESSING", pipeline=[], decision_codes=[])
        ids.append(inv)
    # invoices need a document (FK); reuse a minimal one
    from app.models import InvoiceDocument
    doc = InvoiceDocument(original_filename="r.pdf", safe_filename="r.pdf", sha256="r" * 64, file_size=1, validation_status="accepted")
    db.add(doc)
    db.flush()
    for inv in ids:
        inv.document_id = doc.id
        db.add(inv)
    db.commit()
    barrier = threading.Barrier(2)
    results = {}

    def worker(inv_id):
        barrier.wait()
        results[inv_id] = reserve(po.id, inv_id, {item.id: D("6000")}, D("60000"), D("0"), D("1"))

    threads = [threading.Thread(target=worker, args=(i.id,)) for i in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    outcomes = sorted(r.reserved for r in results.values())
    assert outcomes == [False, True], "exactly one of two simultaneous ₹60,000 invoices fits a ₹1,00,000 PO"
    loser = next(r for r in results.values() if not r.reserved)
    assert loser.excess_value == D("20000.00") and loser.prior.value_at_po_price == D("60000")
    db.expire_all()
    assert len(db.scalars(select(PoAllocation).where(PoAllocation.po_id == po.id)).all()) == 1


# ------------------------------------------------------------------ end to end
def test_ec4_split_billing_detects_excess_and_reserves_nothing(client, db):
    i1, i2 = _up(client, "EC4_indus_inv1_IPI-0411.pdf"), _up(client, "EC4_indus_inv2_IPI-0457.pdf")
    i3 = _up(client, "EC4_indus_inv3_IPI-0502.pdf")
    assert i1["decision_codes"] == [] and i2["decision_codes"] == []
    assert set(i3["decision_codes"]) == {"PO_OVERBILLED", "QTY_OVER_PO", "QTY_OVER_RECEIVED"}
    allocs = {a.invoice_id: a for a in db.scalars(select(PoAllocation))}
    assert set(allocs) == {i1["id"], i2["id"]} and allocs[i1["id"]].amount == D("40000")
    rec = db.scalar(select(ReconciliationResult).where(ReconciliationResult.invoice_id == i3["id"]))
    assert (rec.previously_allocated, rec.this_invoice_amount, rec.status) == (D("75000"), D("40000"), "discrepancy")
    view = client.get(f"/api/invoices/{i3['id']}/reconciliation").json()
    assert [a["public_id"] for a in view["po"]["allocations"]] == [i1["public_id"], i2["public_id"]]
    over = next(c for c in client.get(f"/api/invoices/{i3['id']}/checks").json()["checks"] if c["finding"] == "PO_OVERBILLED")
    assert "₹15,000.00" in over["message"] and i1["public_id"] in over["message"]


def test_ec5_bundle_reconciles_offline(client, db):
    inv = _up(client, "EC5_deccan_bundled_package.pdf")
    assert inv["decision_codes"] == []
    rec = client.get(f"/api/invoices/{inv['id']}/reconciliation").json()["reconciliation"]
    assert rec["match_type"] == "bundled" and rec["lines"][0]["match"] == "bundled"
    assert [c["line_no"] for c in rec["lines"][0]["po_lines"]] == [1, 2, 3] and rec["remaining_after"] == "0.00"


def test_ec6_price_variance_is_not_overbilling(client, db):
    inv = _up(client, "EC6a_vindhya_price_10500.pdf")
    # no PO_OVERBILLED: excess is price, not quantity (and since Phase 5 the price variance is resolved by memory)
    assert "PO_OVERBILLED" not in inv["decision_codes"] and inv["decision_codes"] == []
    var = next(c for c in client.get(f"/api/invoices/{inv['id']}/checks").json()["checks"] if c["finding"] == "PRICE_VARIANCE")
    assert var["evidence"]["variance_pct"] == "5.00" and var["evidence"]["impact"] == "2000.00"


def test_po_specific_tolerance_overrides_policy(client, db):
    _po(db, "PO-2026-0601").price_tolerance_pct = D("6")
    db.commit()
    inv = _up(client, "EC6a_vindhya_price_10500.pdf")
    assert "PRICE_VARIANCE" not in inv["decision_codes"]


def test_partial_delivery_flagged(client):
    inv = _up(client, "X2_deccan_partial_delivery.pdf")
    assert inv["decision_codes"] == ["QTY_OVER_RECEIVED"]


def test_duplicates_never_reserve_and_reprocess_releases(client, db):
    from app.services import config_service

    config_service.set_value(db, "approval.auto_approve_limit", "50000", changed_by="admin", reason="keep H1 non-final")
    db.commit()
    original = _up(client, "H1_sahyadri_SOS-1142.pdf")
    dup = _up(client, "EC3a_sahyadri_resent_scan.jpg")
    assert dup["status"] == "REJECTED"
    assert db.scalar(select(PoAllocation).where(PoAllocation.invoice_id == dup["id"])) is None
    r = client.post(f"/api/invoices/{original['id']}/retry-extraction", json={"reason": "test"})
    assert r.status_code == 202, r.text
    db.rollback()  # end this session's read transaction: WAL readers see a snapshot until they do
    old = db.scalar(select(PoAllocation).where(PoAllocation.invoice_id == original["id"]))
    assert old.status == "released"
    new_id = client.get(f"/api/jobs/{r.json()['job_id']}/snapshot").json()["invoices"][0]["id"]
    new = db.scalar(select(PoAllocation).where(PoAllocation.invoice_id == new_id))
    assert new is not None and new.status == "reserved"  # balance freed by the release, not double-counted
