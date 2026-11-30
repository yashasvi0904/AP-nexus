"""Phase 3: vendor verification, GST/HSN rules, arithmetic and duplicate detection (EC-3, EC-7)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models import DuplicateMatch, Invoice, InvoiceCheck, Vendor
from app.rules.financial_rules import check_arithmetic
from app.rules.tax_rules import expected_tax, fiscal_year, hsn_format, supply_type
from app.services.duplicate_service import claim_payable_key, classify, signals
from app.services.facts import InvoiceFacts, LineFacts
from app.services.gst_service import validate_tax
from app.services.vendor_service import verify_vendor
from app.utils.normalize import ocr_canonical
from tests.conftest import sample

OURS = "29AACCN5521L1Z8"


def facts(**kw) -> InvoiceFacts:
    base = dict(invoice_id=None, vendor_name="Sahyadri Office Supplies Pvt Ltd", vendor_gstin="29AAKCS4821M1ZS",
                vendor_gstin_from_text_layer=True, buyer_gstin=OURS, invoice_number="SOS/26-27/9001",
                invoice_date=date(2026, 11, 14), po_number="PO-2026-0101", currency="INR", place_of_supply="29",
                taxable_value=D("71300"), cgst=D("6417"), sgst=D("6417"), igst=None, grand_total=D("84134"),
                lines=[LineFacts(1, "A4 Copier Paper", "4802", D("200"), "REAM", D("245"), None, D("49000")),
                       LineFacts(2, "Box File", "4820", D("50"), "PACK", D("320"), None, D("16000")),
                       LineFacts(3, "Whiteboard Marker", "9608", D("30"), "BOX", D("210"), None, D("6300"))])
    base.update(kw)
    return InvoiceFacts(**base)


def _findings(checks):
    return {c.finding for c in checks if c.finding and c.result != "pass"}


def _vendor(db, f, mode="simulated"):
    return verify_vendor(db, f, company_gstin=OURS, registry_mode=mode, data_dir=get_settings().data_dir, name_min=0.8)


# ------------------------------------------------------------------ vendor
def test_known_active_vendor_passes(db):
    checks, res = _vendor(db, facts())
    assert res.method == "gstin_exact" and res.vendor.vendor_code == "V001"
    assert _findings(checks) == set()
    reg = next(c for c in checks if c.code == "GST_REGISTRATION_STATUS")
    assert "SIMULATED" in reg.evidence["note"]  # never presented as a live GSTN check


def test_blocked_vendor_is_critical(db):
    checks, _ = _vendor(db, facts(vendor_name="Ganga Electricals & Lighting", vendor_gstin="09AAPFG4417D1ZE"))
    blocked = next(c for c in checks if c.finding == "VENDOR_BLOCKED")
    assert blocked.severity == "critical" and "KYC" in blocked.message


def test_inactive_lookalike_vendor_with_cancelled_gst(db):
    checks, res = _vendor(db, facts(vendor_name="Deccan IT Services Pvt Ltd", vendor_gstin="27AADCD7391K1Z7"))
    assert res.vendor.vendor_code == "V007"  # matched by GSTIN, not by the similar name of V002
    assert {"VENDOR_INACTIVE", "GST_REGISTRATION_INACTIVE"} <= _findings(checks)


def test_known_name_with_foreign_gstin_is_a_conflict(db):
    checks, res = _vendor(db, facts(vendor_gstin="27AAPFU0939F1ZV"))  # valid GSTIN, not Sahyadri's
    assert res.vendor is None
    assert {"VENDOR_NAME_GSTIN_CONFLICT", "GST_VERIFICATION_UNAVAILABLE"} <= _findings(checks)


def test_unknown_vendor(db):
    checks, _ = _vendor(db, facts(vendor_name="Brand New Traders", vendor_gstin="27AAPFU0939F1ZV"))
    assert "VENDOR_UNKNOWN" in _findings(checks)


def test_ocr_variant_gstin_is_a_flagged_probable_match(db):
    checks, res = _vendor(db, facts(vendor_gstin="29AAKCS4821M1Z5", vendor_gstin_from_text_layer=False))
    assert res.method == "gstin_ocr_variant" and res.vendor.vendor_code == "V001"
    assert {"VENDOR_GSTIN_OCR_MATCH", "GSTIN_POSSIBLE_MISREAD"} <= _findings(checks)


def test_invalid_gstin_from_text_layer_is_definitive(db):
    checks, _ = _vendor(db, facts(vendor_gstin="29AAKCS4821M1ZT", vendor_gstin_from_text_layer=True))
    c = next(c for c in checks if c.code == "GSTIN_STRUCTURE")
    assert c.finding == "GSTIN_INVALID" and c.severity == "critical" and c.evidence["definitive"] is True


def test_wrong_buyer_and_registry_disabled(db):
    checks, _ = _vendor(db, facts(buyer_gstin="27AAPFU0939F1ZV"), mode="disabled")
    assert {"BILLED_TO_WRONG_ENTITY", "GST_VERIFICATION_UNAVAILABLE"} <= _findings(checks)


# ------------------------------------------------------------------ tax
def _tax(db, f, vendor_code="V001"):
    v = db.scalar(select(Vendor).where(Vendor.vendor_code == vendor_code))
    return validate_tax(db, f, v, company_state="29", tax_tol=D("1"))[0]


def test_intra_state_correct_tax(db):
    checks = _tax(db, facts())
    assert _findings(checks) == set()
    assert "matches the recomputed tax" in next(c for c in checks if c.code == "TAX_AMOUNT").message


def test_ec7_igst_on_intra_state_supply(db):
    checks = _tax(db, facts(taxable_value=D("85000"), cgst=None, sgst=None, igst=D("15300"), grand_total=D("100300"),
                            lines=[LineFacts(1, "Chair", "9401", D("10"), "NOS", D("8500"), None, D("85000"))]))
    assert _findings(checks) == {"TAX_TYPE_MISMATCH"}
    amount = next(c for c in checks if c.code == "TAX_AMOUNT")
    assert "wrong head" in amount.message and "CGST ₹7,650.00 + SGST ₹7,650.00" in amount.message


def test_inter_state_charging_cgst_sgst(db):
    checks = _tax(db, facts(vendor_gstin="24AAJFI6652R1ZO", cgst=D("3600"), sgst=D("3600"), igst=None, taxable_value=D("40000"),
                            lines=[LineFacts(1, "Carton", "4819", D("4000"), "NOS", D("10"), None, D("40000"))]), vendor_code="V004")
    assert "TAX_TYPE_MISMATCH" in _findings(checks)


def test_wrong_rate_amount_mismatch(db):
    checks = _tax(db, facts(cgst=D("4278"), sgst=D("4278")))  # 12% instead of 18%
    m = next(c for c in checks if c.finding == "TAX_AMOUNT_MISMATCH")
    assert "₹12,834.00" in m.message  # expected total tax at 18%


def test_printed_line_rate_mismatch_and_unknown_hsn(db):
    lines = [LineFacts(1, "Paper", "4802", D("200"), "REAM", D("245"), D("12"), D("49000")),
             LineFacts(2, "Mystery", "1234", D("1"), "NOS", D("100"), None, D("100"))]
    f = _findings(_tax(db, facts(lines=lines)))
    assert {"GST_RATE_MISMATCH", "HSN_UNKNOWN", "TAX_NOT_VERIFIABLE"} <= f


def test_rounding_within_tolerance_passes(db):
    assert _findings(_tax(db, facts(cgst=D("6417.40"), sgst=D("6416.60")))) >= {"CGST_SGST_UNEQUAL"}
    assert "TAX_AMOUNT_MISMATCH" not in _findings(_tax(db, facts(cgst=D("6417.40"), sgst=D("6417.40"))))


def test_tax_rule_helpers():
    assert supply_type("29", "29") == "intra" and supply_type("27", "29") == "inter"
    assert hsn_format("998533") == (True, "SAC") and hsn_format("4802")[0] and not hsn_format("48")[0]
    assert expected_tax({D("18"): D("71300")}, "intra") == {"cgst": D("6417.00"), "sgst": D("6417.00"), "igst": D("0"), "total": D("12834.00")}
    assert fiscal_year(date(2026, 11, 14)) == "2026-27" and fiscal_year(date(2027, 3, 31)) == "2026-27"


# ------------------------------------------------------------------ arithmetic
def test_arithmetic_happy():
    assert _findings(check_arithmetic(facts(), D("1"))) == set()


@pytest.mark.parametrize("kw,finding", [
    ({"lines": [LineFacts(1, "x", "4802", D("200"), "REAM", D("245"), None, D("48000"))], "taxable_value": D("48000"),
      "cgst": D("4320"), "sgst": D("4320"), "grand_total": D("56640")}, "LINE_ARITHMETIC_MISMATCH"),
    ({"taxable_value": D("72300")}, "SUBTOTAL_MISMATCH"),
    ({"grand_total": D("84934")}, "TOTAL_MISMATCH"),
    ({"round_off": D("5"), "grand_total": D("84139")}, "ROUND_OFF_EXCESSIVE"),
])
def test_arithmetic_failures(kw, finding):
    assert finding in _findings(check_arithmetic(facts(**kw), D("1")))


def test_discount_and_freight_are_accounted_for():
    f = facts(discount=D("1300"), freight=D("500"), taxable_value=D("70500"), cgst=D("6345"), sgst=D("6345"), grand_total=D("83190"))
    assert _findings(check_arithmetic(f, D("1"))) == set()


# ------------------------------------------------------------------ duplicates (unit)
def _inv(**kw):
    base = dict(id=1, public_id="APN-1", document_id=1, vendor_id=1, vendor_gstin_extracted="29AAKCS4821M1ZS",
                invoice_number="SOS/26-27/1142", invoice_date=date(2026, 11, 14), grand_total=D("84134"), status="PROCESSING")
    base.update(kw)
    inv = Invoice(**base)
    inv.items = []
    return inv


def test_ocr_equivalent_invoice_numbers():
    assert ocr_canonical("SOS/26-27/1142") == ocr_canonical("S0S/26-27/1142")
    s = signals(_inv(invoice_number="S0S/26-27/1142"), _inv(), None, None)
    assert s["invoice_no_ocr_equivalent"] and classify(s, "PROCESSING", 0.65)[0] == "confirmed"


@pytest.mark.parametrize("a,b_status,expected", [
    ({"grand_total": D("90000")}, "PROCESSING", "probable"),                         # same number, different amount
    ({"invoice_number": "SOS/26-27/1143"}, "PROCESSING", "probable"),                # re-issued, same day
    ({"invoice_number": "SOS/26-27/1143", "invoice_date": date(2026, 12, 14)}, "PROCESSING", "none"),  # monthly repeat
    ({}, "REJECTED", "probable"),                                                    # resubmission of a rejected invoice
])
def test_duplicate_classification_rules(a, b_status, expected):
    s = signals(_inv(**a), _inv(id=2), None, None)
    assert classify(s, b_status, 0.65)[0] == expected


# ------------------------------------------------------------------ end-to-end through the API
def _up(client, name):
    body = client.post("/api/invoices/upload", files={"file": (name, sample(name))}).json()
    return client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()["invoices"]


def test_happy_path_validation_records_evidence(client, db):
    inv_id = _up(client, "H1_sahyadri_SOS-1142.pdf")[0]["id"]
    inv = db.get(Invoice, inv_id)
    assert inv.vendor_id is not None and inv.decision_codes == [] and inv.payable_key
    rows = db.scalars(select(InvoiceCheck).where(InvoiceCheck.invoice_id == inv_id)).all()
    assert len(rows) >= 12 and all(r.result == "pass" for r in rows)
    stages = {s["key"]: s["status"] for s in inv.pipeline}
    assert all(stages[k] == "passed" for k in ("vendor", "tax", "arithmetic", "duplicates"))
    assert stages["po_match"] == "passed" and stages["grn_match"] == "passed" and stages["exceptions"] == "passed"
    assert stages["decision"] == "passed" and inv.status == "APPROVED"


def test_ec3_rescanned_copy_rejected_and_reissue_flagged(client, db):
    original = _up(client, "H1_sahyadri_SOS-1142.pdf")[0]
    dup = _up(client, "EC3a_sahyadri_resent_scan.jpg")[0]
    assert dup["status"] == "REJECTED" and dup["decision_codes"] == ["DUPLICATE_CONFIRMED"]
    d = db.get(Invoice, dup["id"])
    assert d.duplicate_of_id == original["id"] and d.payable_key is None
    assert db.get(Invoice, original["id"]).payable_key is not None
    m = db.scalar(select(DuplicateMatch).where(DuplicateMatch.invoice_id == dup["id"]))
    assert m.classification == "confirmed" and m.signals["same_vendor"] and m.signals["amount_equal"]
    stages = {s["key"]: s["status"] for s in d.pipeline}
    assert stages["duplicates"] == "failed" and stages["po_match"] == "skipped"  # never reaches PO allocation

    reissue = _up(client, "EC3b_sahyadri_SOS-1143.pdf")[0]
    # agreed policy: an unresolved probable duplicate is PENDING (and holds no PO balance)
    assert reissue["status"] == "PENDING" and "DUPLICATE_PROBABLE" in reissue["decision_codes"]


def test_split_billing_invoices_are_not_duplicates(client):
    _up(client, "EC4_indus_inv1_IPI-0411.pdf")
    inv3 = _up(client, "EC4_indus_inv3_IPI-0502.pdf")[0]  # same amount as inv1, 35 days later
    assert "DUPLICATE_PROBABLE" not in inv3["decision_codes"]


def test_ec7_and_blocked_vendor_findings(client):
    assert _up(client, "EC7_sahyadri_wrong_gst.pdf")[0]["decision_codes"] == ["TAX_TYPE_MISMATCH"]
    assert _up(client, "X1_ganga_blocked_vendor.pdf")[0]["decision_codes"] == ["VENDOR_BLOCKED"]


def test_payable_key_race_is_caught(db, client):
    first = db.get(Invoice, _up(client, "H1_sahyadri_SOS-1142.pdf")[0]["id"])
    twin = Invoice(public_id="APN-TEST-TWIN", document_id=first.document_id, vendor_id=first.vendor_id,
                   invoice_number=first.invoice_number, invoice_date=first.invoice_date, status="PROCESSING", pipeline=[], decision_codes=[])
    db.add(twin)
    db.flush()
    holder = claim_payable_key(db, twin)
    assert holder is not None and holder.id == first.id and twin.payable_key is None
    db.rollback()


def test_checks_endpoint_and_detail_include_evidence(client):
    inv = _up(client, "EC7_sahyadri_wrong_gst.pdf")[0]
    body = client.get(f"/api/invoices/{inv['id']}/checks").json()
    assert body["failed"] == 1
    bad = next(c for c in body["checks"] if c["result"] == "fail")
    assert bad["finding"] == "TAX_TYPE_MISMATCH" and bad["expected"] == "CGST + SGST" and bad["actual"]["igst"] == "15300.00"
    detail = client.get(f"/api/invoices/{inv['id']}").json()
    assert len(detail["checks"]) == body["total"] and detail["duplicates"] == []


def test_true_race_is_caught_by_database_constraint(db, client):
    """Both copies pass the 'already held?' lookup (processed at the same moment): the unique index must decide."""
    from unittest import mock

    first = db.get(Invoice, _up(client, "H1_sahyadri_SOS-1142.pdf")[0]["id"])
    first_key = first.payable_key
    twin = Invoice(public_id="APN-TEST-RACE", document_id=first.document_id, vendor_id=first.vendor_id,
                   invoice_number="S0S/26-27/1142", invoice_date=first.invoice_date, status="PROCESSING",  # OCR variant
                   pipeline=[], decision_codes=[])
    db.add(twin)
    db.flush()
    real = db.scalar
    calls = {"n": 0}

    def blind_first(stmt, *a, **kw):
        calls["n"] += 1
        return None if calls["n"] == 1 else real(stmt, *a, **kw)

    with mock.patch.object(db, "scalar", side_effect=blind_first):
        holder = claim_payable_key(db, twin)
    assert holder is not None and holder.id == first.id and twin.payable_key is None
    db.flush()  # session still usable after the rolled-back savepoint
    assert db.get(Invoice, first.id).payable_key == first_key
    db.rollback()
