from decimal import Decimal

import pytest

from app.utils.files import sanitize_filename, sniff_kind
from app.utils.gstin import compute_check_char, validate_gstin
from app.utils.money import format_inr, pct_diff, q2, to_decimal
from app.utils.normalize import (
    loose_invoice_number,
    normalize_invoice_number,
    normalize_po_number,
    normalize_vendor_name,
)


# ---------- GSTIN ----------
def test_gstin_known_public_example_is_valid():
    assert validate_gstin("27AAPFU0939F1ZV").is_valid


@pytest.mark.parametrize("gstin", ["29AAKCS4821M1ZS", "27AADCD7314K1ZK", "24AAJFI6652R1ZO", "23AAFFV3398H1ZX"])
def test_seed_gstins_are_valid(gstin):
    r = validate_gstin(gstin)
    assert r.is_valid, r.errors
    assert r.state_name is not None


def test_gstin_normalises_spacing_and_case():
    r = validate_gstin(" 29aakcs4821m1zs ")
    assert r.is_valid and r.normalized == "29AAKCS4821M1ZS"


def test_gstin_check_digit_mismatch_detected():
    r = validate_gstin("29AAKCS4821M1ZT")
    assert not r.is_valid
    assert any("Check digit" in e for e in r.errors)
    assert r.expected_check_char == "S"


def test_gstin_single_ocr_misread_is_caught():
    # OCR reading 'O' for '0' in the PAN digits must not pass validation.
    assert not validate_gstin("29AAKCS482IM1ZS").is_valid


def test_gstin_bad_state_and_length():
    assert any("state code" in e for e in validate_gstin("00AAKCS4821M1ZS").errors)
    assert any("15 characters" in e for e in validate_gstin("29AAKCS4821M1Z").errors)
    assert not validate_gstin(None).is_valid


def test_gstin_note_does_not_claim_active_registration():
    assert "does not confirm" in validate_gstin("29AAKCS4821M1ZS").as_dict()["note"]


def test_compute_check_char_rejects_wrong_length():
    with pytest.raises(ValueError):
        compute_check_char("29AAKCS")


# ---------- Money ----------
@pytest.mark.parametrize("raw,expected", [
    ("₹1,18,000.00", Decimal("118000.00")),
    ("Rs. 1,18,000/-", Decimal("118000")),
    ("INR 245.50", Decimal("245.50")),
    ("(1,500.00)", Decimal("-1500.00")),
    ("-12.5", Decimal("-12.5")),
    (118000, Decimal("118000")),
])
def test_to_decimal_parses_indian_formats(raw, expected):
    assert to_decimal(raw) == expected


@pytest.mark.parametrize("raw", ["", None, "N/A", "12.3.4", "abc", True])
def test_to_decimal_returns_none_instead_of_guessing(raw):
    assert to_decimal(raw) is None


def test_to_decimal_refuses_float():
    with pytest.raises(TypeError):
        to_decimal(0.1)


def test_rounding_and_formatting():
    assert q2(Decimal("0.125")) == Decimal("0.13")  # half-up, not banker's
    assert format_inr(Decimal("115000")) == "₹1,15,000.00"
    assert format_inr(Decimal("12345678.9")) == "₹1,23,45,678.90"
    assert format_inr(Decimal("-999")) == "-₹999.00"
    assert pct_diff(Decimal("10500"), Decimal("10000")) == Decimal("5.00")
    assert pct_diff(Decimal("1"), Decimal("0")) is None


# ---------- Normalisation ----------
def test_invoice_number_strict_vs_loose():
    assert normalize_invoice_number("inv/26-27/0042") == "INV26270042"
    assert normalize_invoice_number("INV-0042") != normalize_invoice_number("42")
    assert loose_invoice_number("INV-0042") == loose_invoice_number("Invoice No 42") == "42"


def test_po_number_normalisation():
    assert normalize_po_number("po 2026/101") == "PO-2026-0101"
    assert normalize_po_number("PO#2026-0501") == "PO-2026-0501"
    assert normalize_po_number(None) is None


def test_vendor_name_normalisation():
    assert normalize_vendor_name("M/s. Sahyadri Office Supplies Pvt. Ltd.") == "sahyadri office supplies"
    assert normalize_vendor_name("Ganga Electricals & Lighting") == normalize_vendor_name("Ganga Electricals and Lighting")


# ---------- Files ----------
def test_sniffing():
    assert sniff_kind(b"%PDF-1.7 ...") == "pdf"
    assert sniff_kind(b"junk\n%PDF-1.4") == "pdf"
    assert sniff_kind(b"\x89PNG\r\n\x1a\n....") == "png"
    assert sniff_kind(b"\xff\xd8\xff\xe0") == "jpeg"
    assert sniff_kind(b"PK\x03\x04") == "zip"
    assert sniff_kind(b"MZ\x90") == "exe"
    assert sniff_kind(b"<!DOCTYPE html><html>") == "html"


@pytest.mark.parametrize("raw,expected", [
    ("../../etc/passwd.pdf", "passwd.pdf"),
    ("C:\\Users\\x\\Invoice 42.pdf", "Invoice_42.pdf"),
    ("ïnvoïce№1.pdf", "invoiceNo1.pdf"),
    ("", "upload"),
    ("....", "upload"),
])
def test_sanitize_filename(raw, expected):
    assert sanitize_filename(raw) == expected
