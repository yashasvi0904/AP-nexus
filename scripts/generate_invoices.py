"""Generate the synthetic demo invoice set into data/sample_invoices/.

Run from the repo root with the backend venv:
    backend/.venv/Scripts/python scripts/generate_invoices.py      (Windows)
    backend/.venv/bin/python scripts/generate_invoices.py          (macOS/Linux)

Three deliberately different vendor layouts (labels, column names, positions) are used so the
extraction cannot rely on one fixed template. Scanned variants are produced by rasterising and
degrading the clean PDF (rotation, noise, blur, JPEG artefacts). Every file has an entry in
manifest.json with the scenario and the expected ground truth / outcome.
All companies, GSTINs and amounts are fictional.
"""
from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import cv2
import fitz
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "sample_invoices"
MASTER = ROOT / "data" / "master"

VENDORS = {v["vendor_code"]: v for v in json.loads((MASTER / "vendors.json").read_text(encoding="utf-8"))["vendors"]}
COMPANY = json.loads((MASTER / "company.json").read_text(encoding="utf-8"))
STATE_NAMES = {"29": "Karnataka", "27": "Maharashtra", "24": "Gujarat", "33": "Tamil Nadu", "09": "Uttar Pradesh", "23": "Madhya Pradesh"}

D = Decimal
A4 = (595, 842)


# ----------------------------------------------------------------------------------------
def q2(x: Decimal) -> Decimal:
    return x.quantize(D("0.01"), rounding=ROUND_HALF_UP)


def inr(x: Decimal) -> str:
    """Indian grouping without symbol: 1,15,000.00"""
    s = f"{q2(x):.2f}"
    whole, frac = s.split(".")
    neg = whole.startswith("-")
    whole = whole.lstrip("-")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return f"{'-' if neg else ''}{whole}.{frac}"


_ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def _words_below_100(n: int) -> str:
    return _ONES[n] if n < 20 else _TENS[n // 10] + ("" if n % 10 == 0 else "-" + _ONES[n % 10])


def _words_below_1000(n: int) -> str:
    h, r = divmod(n, 100)
    out = (_ONES[h] + " hundred") if h else ""
    if r:
        out += (" " if out else "") + _words_below_100(r)
    return out


def rupees_in_words(x: Decimal) -> str:
    n = int(q2(x))
    if n == 0:
        return "Rupees Zero Only"
    parts = []
    for div, name in ((10_000_000, "crore"), (100_000, "lakh"), (1000, "thousand")):
        v, n = divmod(n, div)
        if v:
            parts.append(_words_below_1000(v) + " " + name)
    if n:
        parts.append(_words_below_1000(n))
    return "Rupees " + " ".join(parts).title() + " Only"


# ----------------------------------------------------------------------------------------
@dataclass
class Line:
    description: str
    hsn: str
    qty: str
    uom: str
    rate: str

    @property
    def amount(self) -> Decimal:
        return q2(D(self.qty) * D(self.rate))


@dataclass
class InvoiceSpec:
    key: str
    vendor: str
    template: str  # A | B | C
    invoice_no: str | None
    date: str
    po: str | None
    lines: list[Line]
    due: str | None = None
    tax_mode: str | None = None  # intra | inter; default from states
    gst_rate: str = "18"
    note: str | None = None

    @property
    def v(self) -> dict:
        return VENDORS[self.vendor]

    def totals(self) -> dict[str, Decimal]:
        taxable = sum((ln.amount for ln in self.lines), D("0"))
        mode = self.tax_mode or ("intra" if self.v["state_code"] == COMPANY["state_code"] else "inter")
        rate = D(self.gst_rate)
        if mode == "intra":
            cgst = sgst = q2(taxable * rate / 200)
            igst = D("0")
        else:
            cgst = sgst = D("0")
            igst = q2(taxable * rate / 100)
        raw = taxable + cgst + sgst + igst
        grand = raw.quantize(D("1"), rounding=ROUND_HALF_UP)
        return {"taxable": taxable, "cgst": cgst, "sgst": sgst, "igst": igst, "round_off": grand - raw,
                "grand": q2(grand), "mode": mode}

    def ground_truth(self) -> dict:
        t = self.totals()
        return {
            "vendor_name": self.v["legal_name"], "vendor_gstin": self.v["gstin"], "invoice_number": self.invoice_no,
            "invoice_date": _iso(self.date), "po_number": self.po, "taxable_value": str(t["taxable"]),
            "cgst": str(t["cgst"]) if t["mode"] == "intra" else None, "sgst": str(t["sgst"]) if t["mode"] == "intra" else None,
            "igst": str(t["igst"]) if t["mode"] == "inter" else None, "grand_total": str(t["grand"]),
            "line_count": len(self.lines),
        }


def _iso(ddmmyyyy: str) -> str:
    d, m, y = ddmmyyyy.split("-")
    return f"{y}-{m}-{d}"


# ---------------------------------------------------------------------------------------- drawing
class Canvas:
    def __init__(self, page: fitz.Page):
        self.p = page

    def text(self, x, y, s, size=9, bold=False, color=(0, 0, 0)):
        self.p.insert_text((x, y), s, fontsize=size, fontname="hebo" if bold else "helv", color=color)

    def rtext(self, x_right, y, s, size=9, bold=False):
        w = fitz.get_text_length(s, fontname="hebo" if bold else "helv", fontsize=size)
        self.text(x_right - w, y, s, size, bold)

    def ctext(self, y, s, size=9, bold=False):
        w = fitz.get_text_length(s, fontname="hebo" if bold else "helv", fontsize=size)
        self.text((A4[0] - w) / 2, y, s, size, bold)

    def hline(self, y, x0=40, x1=555, width=0.6):
        self.p.draw_line((x0, y), (x1, y), width=width)

    def box(self, x0, y0, x1, y1, width=0.6, fill=None):
        self.p.draw_rect(fitz.Rect(x0, y0, x1, y1), width=width, fill=fill)


def _vendor_block(c: Canvas, v: dict, x: float, y: float, gst_label: str = "GSTIN") -> float:
    c.text(x, y, v["legal_name"], 13, bold=True)
    for i, part in enumerate(_wrap(v["address"], 60)):
        c.text(x, y + 14 + i * 11, part, 8.5)
    y2 = y + 14 + len(_wrap(v["address"], 60)) * 11
    c.text(x, y2 + 2, f"{gst_label}: {v['gstin']}", 9, bold=True)
    c.text(x, y2 + 14, f"Email: {v['email']}   Ph: {v['phone']}", 8)
    return y2 + 14


def _buyer_block(c: Canvas, x: float, y: float, title: str = "Bill To") -> None:
    c.text(x, y, f"{title}:", 8.5, bold=True)
    c.text(x, y + 12, COMPANY["legal_name"], 9.5, bold=True)
    for i, part in enumerate(_wrap(COMPANY["address"], 48)):
        c.text(x, y + 24 + i * 10.5, part, 8)
    c.text(x, y + 24 + len(_wrap(COMPANY["address"], 48)) * 10.5 + 2, f"GSTIN: {COMPANY['gstin']}", 8.5)


def _wrap(s: str, width: int) -> list[str]:
    words, lines, cur = s.split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return lines


def _footer(c: Canvas, spec: InvoiceSpec, y: float) -> None:
    t = spec.totals()
    c.text(40, y, "Amount in words:", 8.5, bold=True)
    c.text(118, y, rupees_in_words(t["grand"]), 8.5)
    v = spec.v
    c.text(40, y + 22, f"Bank: Nexus Fictional Bank  A/c No: XXXXXX{v['bank_account_last4']}  IFSC: {v['bank_ifsc']}", 8)
    if spec.note:
        c.text(40, y + 36, spec.note, 8)
    c.rtext(555, y + 50, f"For {v['legal_name']}", 9, bold=True)
    c.rtext(555, y + 86, "Authorised Signatory", 8.5)
    c.ctext(810, "This is a computer generated invoice.", 7.5)


def render_template_a(page: fitz.Page, s: InvoiceSpec) -> None:
    """Classic Indian 'TAX INVOICE' layout (Sahyadri, Kaveri, Ganga)."""
    c = Canvas(page)
    t = s.totals()
    _vendor_block(c, s.v, 40, 52)
    c.rtext(555, 56, "TAX INVOICE", 16, bold=True)
    c.rtext(555, 70, "Original for Recipient", 7.5)
    c.hline(122, width=1.2)
    _buyer_block(c, 40, 140)
    c.text(40, 214, f"Place of Supply: {STATE_NAMES[COMPANY['state_code']]} ({COMPANY['state_code']})", 8.5)
    meta = []
    if s.invoice_no:
        meta.append(("Invoice No:", s.invoice_no))
    meta.append(("Invoice Date:", s.date))
    if s.po:
        meta.append(("PO Ref:", s.po))
    if s.due:
        meta.append(("Due Date:", s.due))
    meta.append(("Payment Terms:", f"Net {s.v['payment_terms_days']} days"))
    for i, (k, val) in enumerate(meta):
        c.text(340, 150 + i * 14, k, 9, bold=True)
        c.text(430, 150 + i * 14, val, 9)
    # table
    y0 = 236
    c.box(40, y0, 555, y0 + 18, fill=(0.92, 0.92, 0.92))
    cols = [(46, "S.No"), (76, "Description"), (300, "HSN"), (352, "Qty"), (392, "UOM")]
    for x, h in cols:
        c.text(x, y0 + 12, h, 8.5, bold=True)
    c.rtext(480, y0 + 12, "Rate", 8.5, bold=True)
    c.rtext(550, y0 + 12, "Amount", 8.5, bold=True)
    y = y0 + 32
    for i, ln in enumerate(s.lines, 1):
        c.text(50, y, str(i), 9)
        c.text(76, y, ln.description, 9)
        c.text(300, y, ln.hsn, 9)
        c.text(352, y, ln.qty, 9)
        c.text(392, y, ln.uom, 9)
        c.rtext(480, y, inr(D(ln.rate)), 9)
        c.rtext(550, y, inr(ln.amount), 9)
        y += 18
    c.hline(y - 6)
    rows = [("Taxable Value", t["taxable"])]
    half = D(s.gst_rate) / 2
    if t["mode"] == "intra":
        rows += [(f"CGST @ {half.normalize()}%", t["cgst"]), (f"SGST @ {half.normalize()}%", t["sgst"])]
    else:
        rows += [(f"IGST @ {s.gst_rate}%", t["igst"])]
    rows.append(("Round Off", t["round_off"]))
    y += 10
    for k, val in rows:
        c.text(360, y, k, 9)
        c.rtext(550, y, inr(val), 9)
        y += 15
    c.box(355, y - 11, 555, y + 7, width=1)
    c.text(360, y + 1, "Grand Total (Rs.)", 10, bold=True)
    c.rtext(550, y + 1, inr(t["grand"]), 10, bold=True)
    _footer(c, s, y + 36)


def render_template_b(page: fitz.Page, s: InvoiceSpec) -> None:
    """Tally-style 'INVOICE' layout with different labels (Deccan IT, Nilgiri)."""
    c = Canvas(page)
    t = s.totals()
    c.ctext(48, "INVOICE", 15, bold=True)
    c.box(40, 60, 555, 205)
    c.p.draw_line((300, 60), (300, 205), width=0.6)
    _vendor_block(c, s.v, 46, 76, gst_label="GSTIN/UIN")
    meta = []
    if s.invoice_no:
        meta.append(("Bill No.", s.invoice_no))
    meta.append(("Dated", s.date))
    if s.po:
        meta.append(("Buyer's Order No.", s.po))
    meta.append(("Mode/Terms of Payment", f"{s.v['payment_terms_days']} days"))
    for i, (k, val) in enumerate(meta):
        c.text(306, 76 + i * 26, k, 8)
        c.text(306, 88 + i * 26, val, 9.5, bold=True)
    _buyer_block(c, 46, 222, title="Buyer (Bill to)")
    c.text(306, 234, f"State Name: {STATE_NAMES[COMPANY['state_code']]}, Code: {COMPANY['state_code']}", 8.5)
    y0 = 300
    c.box(40, y0, 555, y0 + 18, fill=(0.9, 0.93, 0.97))
    for x, h in [(44, "Sl"), (62, "Description of Goods/Services"), (318, "HSN/SAC"), (362, "Quantity")]:
        c.text(x, y0 + 12, h, 8.5, bold=True)
    c.rtext(458, y0 + 12, "Rate", 8.5, bold=True)
    c.text(463, y0 + 12, "per", 8.5, bold=True)
    c.rtext(551, y0 + 12, "Amount", 8.5, bold=True)
    y = y0 + 32
    for i, ln in enumerate(s.lines, 1):
        c.text(46, y, str(i), 9)
        c.text(62, y, ln.description, 9)
        c.text(318, y, ln.hsn, 9)
        c.text(362, y, f"{ln.qty} {ln.uom}", 9)
        c.rtext(458, y, inr(D(ln.rate)), 9)
        c.text(463, y, ln.uom, 8)
        c.rtext(551, y, inr(ln.amount), 9)
        y += 18
    c.hline(y - 6)
    y += 10
    c.text(330, y, "Sub Total", 9)
    c.rtext(551, y, inr(t["taxable"]), 9)
    y += 15
    if t["mode"] == "intra":
        half = (D(s.gst_rate) / 2).normalize()
        for k, val in ((f"Add: CGST @ {half}%", t["cgst"]), (f"Add: SGST @ {half}%", t["sgst"])):
            c.text(330, y, k, 9)
            c.rtext(551, y, inr(val), 9)
            y += 15
    else:
        c.text(330, y, f"Add: IGST @ {s.gst_rate}%", 9)
        c.rtext(551, y, inr(t["igst"]), 9)
        y += 15
    c.hline(y - 5, 325, 555, 1)
    c.text(330, y + 8, "Total Amount Payable", 10, bold=True)
    c.rtext(551, y + 8, f"Rs. {inr(t['grand'])}", 10, bold=True)
    _footer(c, s, y + 40)


def render_template_c(page: fitz.Page, s: InvoiceSpec) -> None:
    """Modern minimal layout with right-hand header and different wording (Indus, Vindhya)."""
    c = Canvas(page)
    t = s.totals()
    c.box(0, 0, A4[0], 34, width=0, fill=(0.15, 0.25, 0.45))
    c.text(40, 23, "TAX INVOICE", 14, bold=True, color=(1, 1, 1))
    _vendor_block(c, s.v, 40, 62, gst_label="Our GSTIN")
    meta = []
    if s.invoice_no:
        meta.append(("Inv. Number", s.invoice_no))
    meta.append(("Inv. Date", s.date))
    if s.po:
        meta.append(("Purchase Order", s.po))
    if s.due:
        meta.append(("Payment Due", s.due))
    for i, (k, val) in enumerate(meta):
        c.text(390, 62 + i * 15, k, 8.5)
        c.rtext(555, 62 + i * 15, val, 9, bold=True)
    c.hline(140, width=0.4)
    _buyer_block(c, 40, 156, title="Billed To")
    c.text(340, 168, f"Place of Supply: {STATE_NAMES[COMPANY['state_code']]}", 8.5)
    c.text(340, 180, f"Supply Type: {'Inter-State' if t['mode'] == 'inter' else 'Intra-State'}", 8.5)
    y0 = 236
    c.hline(y0, width=1)
    for x, h in [(40, "#"), (58, "Item"), (316, "HSN Code"), (372, "Qty")]:
        c.text(x, y0 + 13, h, 8.5, bold=True)
    c.rtext(470, y0 + 13, "Unit Price", 8.5, bold=True)
    c.rtext(555, y0 + 13, "Line Total", 8.5, bold=True)
    c.hline(y0 + 19, width=1)
    y = y0 + 34
    for i, ln in enumerate(s.lines, 1):
        c.text(40, y, str(i), 9)
        c.text(58, y, ln.description, 9)
        c.text(316, y, ln.hsn, 9)
        c.text(372, y, f"{ln.qty} {ln.uom}", 9)
        c.rtext(470, y, inr(D(ln.rate)), 9)
        c.rtext(555, y, inr(ln.amount), 9)
        y += 18
    c.hline(y - 6, width=0.4)
    y += 10
    rows = [("Taxable Amount", t["taxable"])]
    if t["mode"] == "intra":
        half = (D(s.gst_rate) / 2).normalize()
        rows += [(f"CGST ({half}%)", t["cgst"]), (f"SGST ({half}%)", t["sgst"])]
    else:
        rows += [(f"IGST ({s.gst_rate}%)", t["igst"])]
    for k, val in rows:
        c.text(380, y, k, 9)
        c.rtext(555, y, inr(val), 9)
        y += 15
    c.box(375, y - 10, 560, y + 8, width=0, fill=(0.9, 0.93, 0.98))
    c.text(380, y + 2, "Invoice Total (INR)", 10, bold=True)
    c.rtext(555, y + 2, inr(t["grand"]), 10, bold=True)
    _footer(c, s, y + 36)


TEMPLATES = {"A": render_template_a, "B": render_template_b, "C": render_template_c}


def render_pdf(specs: list[InvoiceSpec]) -> bytes:
    doc = fitz.open()
    for s in specs:
        page = doc.new_page(width=A4[0], height=A4[1])
        TEMPLATES[s.template](page, s)
    doc.set_metadata({"producer": "AP Nexus synthetic invoice generator", "title": ", ".join(x.key for x in specs)})
    data = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return data


# ---------------------------------------------------------------------------------------- scanning
def rasterize(pdf: bytes, dpi: int) -> np.ndarray:
    doc = fitz.open(stream=pdf, filetype="pdf")
    pix = doc[0].get_pixmap(dpi=dpi)
    img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()
    doc.close()
    return cv2.cvtColor(img, cv2.COLOR_RGB2BGR)


def _rotate(img: np.ndarray, angle: float) -> np.ndarray:
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    return cv2.warpAffine(img, m, (w, h), borderValue=(235, 235, 232))


def degrade(img: np.ndarray, level: str, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    if level == "light":   # a decent office scan
        out = _rotate(img, 1.4)
        out = cv2.GaussianBlur(out, (3, 3), 0)
        out = (out.astype(np.float32) * 0.94 + 8).clip(0, 255)  # paper tint, lower contrast
        out = (out + rng.normal(0, 6, out.shape)).clip(0, 255).astype(np.uint8)
        return out
    if level == "heavy":   # phone photo of a fax of a crumpled printout
        h, w = img.shape[:2]
        small = cv2.resize(img, (int(w * 0.22), int(h * 0.22)), interpolation=cv2.INTER_AREA)
        out = cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)
        out = _rotate(out, 4.0)
        out = cv2.GaussianBlur(out, (15, 15), 0)
        out = cv2.GaussianBlur(out, (9, 9), 0)
        out = (out.astype(np.float32) * 0.55 + 95).clip(0, 255)  # washed out
        out = (out + rng.normal(0, 28, out.shape)).clip(0, 255).astype(np.uint8)
        return out
    raise ValueError(level)


def encode(img: np.ndarray, fmt: str, quality: int = 80) -> bytes:
    if fmt == "jpg":
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    else:
        ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def image_to_pdf(img_bytes: bytes) -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=A4[0], height=A4[1])
    page.insert_image(page.rect, stream=img_bytes)
    data = doc.tobytes(deflate=True)
    doc.close()
    return data


def unrelated_photo() -> bytes:
    """A 'holiday photo' with no text — a vendor attaching the wrong file."""
    h, w = 1200, 1600
    y = np.linspace(0, 1, h)[:, None]
    sky = np.dstack([235 - 60 * y, 200 - 40 * y, 120 + 40 * y]).repeat(w, axis=1).astype(np.uint8)
    img = np.ascontiguousarray(sky)
    cv2.circle(img, (1250, 260), 110, (90, 220, 250), -1)
    pts = np.array([[0, 900], [420, 520], [760, 860], [1100, 480], [1600, 880], [1600, 1200], [0, 1200]], np.int32)
    cv2.fillPoly(img, [pts], (70, 120, 60))
    cv2.rectangle(img, (0, 1050), (1600, 1200), (60, 150, 200), -1)
    img = (img + np.random.default_rng(3).normal(0, 4, img.shape)).clip(0, 255).astype(np.uint8)
    return encode(img, "jpg", 88)


def minimal_docx() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("word/document.xml", "<w:document><w:body><w:p><w:r><w:t>Invoice 1150</w:t></w:r></w:p></w:body></w:document>")
    return buf.getvalue()


# ---------------------------------------------------------------------------------------- scenarios
SOS_LINES = [Line("A4 Copier Paper 75 GSM (500 sheets/ream)", "4802", "200", "REAM", "245.00"),
             Line("Box File, Foolscap (pack of 10)", "4820", "50", "PACK", "320.00"),
             Line("Whiteboard Marker, assorted (box of 10)", "9608", "30", "BOX", "210.00")]

SPECS = {
    "H1": InvoiceSpec("H1", "V001", "A", "SOS/26-27/1142", "14-11-2026", "PO-2026-0101", SOS_LINES, due="14-12-2026"),
    # M1: everything matches, but the HSN code is not in the configured tax reference → medium-severity findings only
    "M1": InvoiceSpec("M1", "V001", "A", "SOS/26-27/1190", "21-11-2026", "PO-2026-0104",
                      [Line("Desk Cleaning Brush Set (pack of 6)", "9603", "40", "NOS", "180.00")], due="21-12-2026"),
    "EC3b": InvoiceSpec("EC3b", "V001", "A", "SOS/26-27/1143", "14-11-2026", "PO-2026-0101", SOS_LINES, due="14-12-2026"),
    "H2": InvoiceSpec("H2", "V005", "B", "NFS/TN/26-27/1187", "26-11-2026", "PO-2026-0901",
                      [Line("Housekeeping services - November 2026 (Bengaluru HQ)", "998533", "1", "MONTH", "120000.00")]),
    "EC1": InvoiceSpec("EC1", "V001", "A", "SOS/26-27/1158", "16-11-2026", "PO-2026-0102",
                       [Line("Ergonomic Office Chair, mesh back", "9401", "10", "NOS", "8500.00")]),
    "EC2": InvoiceSpec("EC2", "V003", "A", None, "03-11-2026", None,
                       [Line("Warehouse loading/unloading services - October 2026", "996791", "1", "MONTH", "45000.00")]),
    "EC4_1": InvoiceSpec("EC4_1", "V004", "C", "IPI/2026/0411", "12-10-2026", "PO-2026-0501",
                         [Line("Corrugated Carton 5-ply, 18x12x12 in", "4819", "4000", "NOS", "10.00")], due="11-11-2026"),
    "EC3c": InvoiceSpec("EC3c", "V004", "C", "IPI/2026/0412", "12-10-2026", "PO-2026-0501",
                        [Line("Corrugated Carton 5-ply, 18x12x12 in", "4819", "4000", "NOS", "10.00")], due="11-11-2026"),
    "EC4_2": InvoiceSpec("EC4_2", "V004", "C", "IPI/2026/0457", "26-10-2026", "PO-2026-0501",
                         [Line("Corrugated Carton 5-ply, 18x12x12 in", "4819", "3500", "NOS", "10.00")], due="25-11-2026"),
    "EC4_3": InvoiceSpec("EC4_3", "V004", "C", "IPI/2026/0502", "16-11-2026", "PO-2026-0501",
                         [Line("Corrugated Carton 5-ply, 18x12x12 in", "4819", "4000", "NOS", "10.00")], due="16-12-2026"),
    "EC5": InvoiceSpec("EC5", "V002", "B", "DITS/2026-27/0733", "24-10-2026", "PO-2026-0302",
                       [Line("IT Equipment Package (Laptop + 27in Monitor + USB-C Dock)", "8471", "5", "SET", "80000.00")]),
    "EC6a": InvoiceSpec("EC6a", "V008", "C", "VEW/26-27/0231", "13-11-2026", "PO-2026-0601",
                        [Line("HPK-200 Hydraulic Pump Service Kit", "8413", "4", "NOS", "10500.00"),
                         Line("Hydraulic Seal Set, 50mm", "4016", "20", "SET", "450.00")], due="13-12-2026"),
    "EC6b": InvoiceSpec("EC6b", "V008", "C", "VEW/26-27/0246", "20-11-2026", "PO-2026-0602",
                        [Line("HPK-200 Hydraulic Pump Service Kit", "8413", "2", "NOS", "10800.00")], due="20-12-2026"),
    "EC7": InvoiceSpec("EC7", "V001", "A", "SOS/26-27/1171", "18-11-2026", "PO-2026-0102",
                       [Line("Ergonomic Office Chair, mesh back", "9401", "10", "NOS", "8500.00")], due="18-12-2026",
                       tax_mode="inter"),
    "X1": InvoiceSpec("X1", "V006", "A", "GEL/2026/0617", "05-11-2026", "PO-2026-0801",
                      [Line("LED Panel Light 40W, 2x2 ft", "9405", "60", "NOS", "1150.00")]),
    "X2": InvoiceSpec("X2", "V002", "B", "DITS/2026-27/0790", "11-11-2026", "PO-2026-0303",
                      [Line("Laser Printer, monochrome, duplex", "8443", "4", "NOS", "24000.00")]),
}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.iterdir():
        if old.is_file():
            old.unlink()
    manifest: list[dict] = []

    def emit(filename: str, data: bytes, scenario: str, expected_status: str, expect: dict | None, notes: str, invoices: list[str] | None = None):
        (OUT / filename).write_bytes(data)
        manifest.append({"file": filename, "scenario": scenario, "expected_status": expected_status,
                         "invoices": invoices or [], "ground_truth": expect, "notes": notes})

    gt = {k: s.ground_truth() for k, s in SPECS.items()}
    pdf = {k: render_pdf([s]) for k, s in SPECS.items()}

    emit("H1_sahyadri_SOS-1142.pdf", pdf["H1"], "H1 happy path (digital PDF, intra-state CGST+SGST)", "APPROVED", gt["H1"],
         "Matches PO-2026-0101 and GRN-2026-0101 exactly.", ["H1"])
    scan_h2 = encode(degrade(rasterize(pdf["H2"], 200), "light"), "jpg", 72)
    emit("H2_nilgiri_scanned.pdf", image_to_pdf(scan_h2), "H2 happy path (scanned PDF, skewed and noisy, inter-state IGST)", "APPROVED",
         gt["H2"], "No text layer: requires OCR with deskew/denoise.", ["H2"])
    emit("EC1_unreadable_scan.jpg", encode(degrade(rasterize(pdf["EC1"], 150), "heavy"), "jpg", 30),
         "EC-1 completely unreadable scan", "PENDING", None, "Must not be guessed: request a readable copy.", ["EC1"])
    emit("EC2_kaveri_missing_fields.pdf", pdf["EC2"], "EC-2 missing invoice number and PO reference", "PENDING", gt["EC2"],
         "Invoice number and PO are absent (not unreadable).", ["EC2"])
    emit("EC3a_sahyadri_resent_scan.jpg", encode(degrade(rasterize(pdf["H1"], 200), "light"), "jpg", 75),
         "EC-3a confirmed duplicate: H1 re-sent as a phone scan under a different filename", "REJECTED", gt["H1"],
         "Different bytes, different format, same invoice.", ["H1"])
    emit("EC3b_sahyadri_SOS-1143.pdf", pdf["EC3b"], "EC-3b probable duplicate: same vendor/date/amount/lines, new invoice number",
         "PENDING", gt["EC3b"], "Could be a re-issue; needs human confirmation.", ["EC3b"])
    emit("EC4_indus_inv1_IPI-0411.pdf", pdf["EC4_1"], "EC-4 split billing — invoice 1 of 3 (Rs 40,000 taxable)", "APPROVED", gt["EC4_1"], "", ["EC4_1"])
    emit("EC4_indus_inv2_IPI-0457.pdf", pdf["EC4_2"], "EC-4 split billing — invoice 2 of 3 (Rs 35,000 taxable)", "APPROVED", gt["EC4_2"], "", ["EC4_2"])
    emit("EC3c_indus_reissued_IPI-0412.pdf", pdf["EC3c"],
         "EC-3c probable duplicate of EC-4 invoice 1 (new number, same vendor/date/amount) while the PO still has headroom",
         "PENDING", gt["EC3c"], "Must stay PENDING and must NOT reserve PO balance until a reviewer clears it.", ["EC3c"])
    emit("EC4_indus_inv3_IPI-0502.pdf", pdf["EC4_3"], "EC-4 split billing — invoice 3 of 3 pushes cumulative to Rs 1,15,000 vs PO Rs 1,00,000",
         "PENDING", gt["EC4_3"], "Rs 15,000 / 1,500 cartons over PO.", ["EC4_3"])
    emit("EC4_indus_inv1+inv2_combined.pdf", render_pdf([SPECS["EC4_1"], SPECS["EC4_2"]]),
         "Multi-invoice PDF: invoices 1 and 2 in one file (document boundary detection)", "APPROVED x2",
         {"invoices": [gt["EC4_1"], gt["EC4_2"]]}, "Alternative to uploading inv1 and inv2 separately.", ["EC4_1", "EC4_2"])
    emit("EC5_deccan_bundled_package.pdf", pdf["EC5"], "EC-5 bundled line 'IT Equipment Package' vs 3 PO lines", "APPROVED or PENDING",
         gt["EC5"], "5 x Rs 80,000 = Rs 62,000 + 11,500 + 6,500 per set.", ["EC5"])
    emit("EC6a_vindhya_price_10500.pdf", pdf["EC6a"], "EC-6a recurring price variance covered by memory CA-2026-014", "APPROVED", gt["EC6a"],
         "HPK-200 at Rs 10,500 vs PO Rs 10,000 (+5%).", ["EC6a"])
    emit("EC6b_vindhya_price_10800.pdf", pdf["EC6b"], "EC-6b price variance beyond memory scope (Rs 10,800 > ceiling Rs 10,500)", "PENDING",
         gt["EC6b"], "", ["EC6b"])
    emit("EC7_sahyadri_wrong_gst.pdf", pdf["EC7"], "EC-7 intra-state supply invoiced with IGST", "PENDING", gt["EC7"],
         "KA to KA must be CGST+SGST.", ["EC7"])
    emit("X1_ganga_blocked_vendor.pdf", pdf["X1"], "Blocked vendor", "REJECTED", gt["X1"], "", ["X1"])
    emit("X2_deccan_partial_delivery.pdf", pdf["X2"], "Partial delivery: billed 4, received 2", "PENDING", gt["X2"], "", ["X2"])
    emit("M1_sahyadri_hsn_unknown.pdf", pdf["M1"], "HSN code not in the tax reference (rate cannot be verified) — medium-priority review",
         "PENDING", gt["M1"], "PO, GRN, vendor and arithmetic all match; only the GST rate is unverifiable.", ["M1"])

    # EC-8: invalid / unsupported uploads
    doc = fitz.open(stream=pdf["H1"], filetype="pdf")
    emit("EC8_password_protected.pdf", doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="sos2026", owner_pw="x"),
         "EC-8 password-protected PDF", "UPLOAD_REJECTED:FILE_ENCRYPTED", None, "")
    doc.close()
    emit("EC8_corrupted.pdf", b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n" + np.random.default_rng(11).integers(0, 256, 6000, dtype=np.uint8).tobytes(),
         "EC-8 corrupted PDF", "UPLOAD_REJECTED:FILE_CORRUPTED", None, "")
    emit("EC8_invoice_word_doc.pdf", minimal_docx(), "EC-8 Word document renamed to .pdf", "UPLOAD_REJECTED:FILE_UNSUPPORTED_TYPE", None, "")
    emit("EC8_IMG_2041_wrong_attachment.jpg", unrelated_photo(), "EC-8 unrelated image (no invoice content)",
         "DOCUMENT_REJECTED:NOT_AN_INVOICE", None, "Readable image with no invoice content.")

    (OUT / "manifest.json").write_text(json.dumps({
        "_note": "Synthetic demo invoices. Generated by scripts/generate_invoices.py — do not edit by hand.",
        "files": manifest}, indent=2), encoding="utf-8")
    print(f"Wrote {len(manifest)} files to {OUT}")
    for m in manifest:
        print(f"  {m['file']:42} {m['expected_status']}")


if __name__ == "__main__":
    main()
