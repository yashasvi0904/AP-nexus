"""Offline, rule-based invoice parser.

Used (1) as the fallback when no LLM is configured/available, and (2) as an independent
cross-check of LLM output — agreement raises confidence, disagreement sends the field to review.

It is layout-agnostic in a limited, explainable way: it finds a *label* ("Invoice No", "Bill No.",
"Inv. Number", ...) and then looks for the value in the same phrase, to its right on the same
row, or directly below it. Values are never computed or inferred.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.services.text_layout import PageText, Row, TextItem
from app.utils.gstin import normalize_gstin
from app.utils.money import to_decimal
from app.utils.parsing import AMOUNT_PATTERN, DATE_PATTERN, parse_date

I = re.IGNORECASE

LABELS: dict[str, list[re.Pattern]] = {
    "invoice_number": [re.compile(p, I) for p in (
        r"tax\s*invoice\s*(no|number|#)\.?", r"invoice\s*(no|number|#)\.?", r"inv\.?\s*(no|number|#)\.?", r"bill\s*(no|number)\.?")],
    "invoice_date": [re.compile(p, I) for p in (r"invoice\s*date", r"inv\.?\s*date", r"bill\s*date", r"^\s*dated\b", r"^\s*date\b")],
    "due_date": [re.compile(p, I) for p in (r"due\s*date", r"payment\s*due")],
    "po_number": [re.compile(p, I) for p in (
        r"(?<![a-z])p\.?\s*o\.?\s*(ref(erence)?|no|number|#)\.?", r"purchase\s*order(\s*(no|number|ref))?",
        r"buyer'?s\s*order\s*(no|number)?\.?", r"order\s*ref(erence)?")],
    "buyer_name": [re.compile(p, I) for p in (r"bill(ed)?\s*to", r"buyer(\s*\(bill\s*to\))?", r"customer")],
    "place_of_supply": [re.compile(p, I) for p in (r"place\s*of\s*supply", r"state\s*name")],
    "payment_terms": [re.compile(p, I) for p in (r"payment\s*terms", r"terms\s*of\s*payment", r"mode\s*/\s*terms\s*of\s*payment")],
    "subtotal": [re.compile(r"sub\s*-?\s*total", I)],
    "taxable_value": [re.compile(r"taxable\s*(value|amount)", I)],
    "discount": [re.compile(r"(?<![a-z])discount", I)],
    "freight": [re.compile(r"freight|shipping|packing\s*(&|and)\s*forwarding|transport(ation)?\s*charges", I)],
    "cgst": [re.compile(r"(?<![a-z])c\s*gst(?!\s*in)", I)],
    "sgst": [re.compile(r"(?<![a-z])(s|ut)\s*gst(?!\s*in)", I)],
    "igst": [re.compile(r"(?<![a-z])i\s*gst(?!\s*in)", I)],
    "round_off": [re.compile(r"round(ing)?\s*-?\s*off", I)],
    "grand_total": [re.compile(p, I) for p in (
        r"grand\s*total", r"total\s*amount\s*payable", r"invoice\s*total", r"(net|total)\s*(amount\s*)?payable",
        r"amount\s*payable", r"total\s*\((rs|inr)")],
}
AMOUNT_FIELDS = {"subtotal", "taxable_value", "discount", "freight", "cgst", "sgst", "igst", "round_off", "grand_total"}
TITLE_RE = re.compile(r"^(tax\s*)?invoice$|original|duplicate|triplicate|recipient|^bill\s*of\s*supply$", I)
GSTIN_RE = re.compile(r"(?<![A-Z0-9])([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z])(?![A-Z0-9])")
GSTIN_LABEL_RE = re.compile(r"gstin(/uin)?\s*[:.\-]?\s*([0-9A-Z]{15})", I)
INVNO_VALUE_RE = re.compile(r"^[A-Z0-9][A-Z0-9/\-_.]{1,30}$", I)
PO_VALUE_RE = re.compile(r"^(PO[\s\-/#]*\d{4}[\s\-/]*\d{3,5}|[A-Z0-9][A-Z0-9/\-_.]{2,25})$", I)
PERCENT_RE = re.compile(r"@?\s*\(?\d+(\.\d+)?\s*%\)?")
LINE_RE = re.compile(
    r"^(?:(?P<sl>\d{1,3})[.)]?\s+)?(?P<desc>[A-Za-z].*?)\s+(?P<hsn>\d{4,8})\s+"
    r"(?P<qty>\d+(?:\.\d+)?)\s*(?P<uom>[A-Za-z]{2,6})?\s*"
    r"(?P<rate>\d{1,3}(?:,\d{2,3})*(?:\.\d{1,2})|\d+\.\d{1,2})\s*(?:(?P<uom2>[A-Za-z]{2,6})\s*)?"
    r"(?P<amt>\d{1,3}(?:,\d{2,3})*\.\d{2}|\d+\.\d{2})$"
)


@dataclass
class Candidate:
    raw: str
    evidence: str
    page: int | None = None
    bbox: tuple | None = None
    source_conf: float = 1.0
    method_conf: float = 0.9
    how: str = "label"


@dataclass
class ParsedLine:
    line_no: int
    description: str
    hsn_sac: str
    quantity: str
    uom: str | None
    unit_price: str
    line_total: str
    evidence: str
    page: int
    conf: float
    arithmetic_ok: bool


@dataclass
class ParseResult:
    fields: dict[str, Candidate] = field(default_factory=dict)
    lines: list[ParsedLine] = field(default_factory=list)
    labels_seen: set[str] = field(default_factory=set)
    is_invoice_like: bool = False


def _clean_value(s: str) -> str:
    return s.strip().strip(":.-#|").strip()


class OfflineParser:
    def __init__(self, pages: list[PageText], buyer_gstin: str | None = None, buyer_name: str | None = None):
        self.pages = pages
        self.buyer_gstin = normalize_gstin(buyer_gstin)
        self.buyer_name = (buyer_name or "").lower()
        self.items: list[TextItem] = [it for p in pages for it in p.items]
        self.rows: list[tuple[int, Row]] = [(p.page, r) for p in pages for r in p.rows]

    # ---- spatial helpers ---------------------------------------------------------------
    def _row_of(self, item: TextItem) -> Row | None:
        for _, row in self.rows:
            if any(i is item for i in row.items):
                return row
        return None

    def _right_of(self, item: TextItem) -> list[TextItem]:
        row = self._row_of(item)
        if not row:
            return []
        return sorted([i for i in row.items if i.bbox[0] >= item.bbox[2] - 2 and i is not item], key=lambda i: i.bbox[0])

    def _below(self, item: TextItem, max_lines: float = 2.6) -> list[TextItem]:
        x0, _, x1, y1 = item.bbox
        h = item.height
        out = [i for i in self.items if i.page == item.page and i is not item and 0 < i.bbox[1] - y1 + h * 0.3 < h * max_lines
               and i.bbox[0] < x1 + h * 2 and i.bbox[2] > x0 - h]
        return sorted(out, key=lambda i: (i.bbox[1], abs(i.bbox[0] - x0)))

    def _find_label(self, name: str) -> list[tuple[TextItem, re.Match]]:
        hits = []
        for pattern in LABELS[name]:
            for it in self.items:
                m = pattern.search(it.text)
                if not m:
                    continue
                if name == "invoice_date" and re.search(r"due", it.text, I):
                    continue
                if name == "grand_total" and re.search(r"sub|words", it.text, I):
                    continue
                hits.append((it, m))
            if hits:
                break  # earlier patterns are more specific; stop at the first that matches
        return hits

    def _value_near(self, item: TextItem, m: re.Match, accept) -> tuple[str, TextItem] | None:
        remainder = _clean_value(item.text[m.end():])
        if remainder:
            v = accept(remainder)
            if v:
                return v, item
        for cand in self._right_of(item)[:3]:
            v = accept(cand.text)
            if v:
                return v, cand
        for cand in self._below(item)[:3]:
            v = accept(cand.text)
            if v:
                return v, cand
        return None

    def _labelled(self, name: str, accept, method_conf: float = 0.92) -> Candidate | None:
        hits = self._find_label(name)
        if hits:
            self.result.labels_seen.add(name)
        for label_item, m in hits:
            found = self._value_near(label_item, m, accept)
            if found:
                value, value_item = found
                evidence = label_item.text if value_item is label_item else f"{label_item.text} {value_item.text}"
                # Confidence comes from how well the VALUE was read; the label was already matched by
                # pattern, so its own OCR score says nothing about the value (it once capped a 0.997 read at 0.83).
                return Candidate(raw=value, evidence=evidence, page=value_item.page, bbox=value_item.bbox,
                                 source_conf=value_item.conf, method_conf=method_conf)
        return None

    # ---- acceptors ---------------------------------------------------------------------
    @staticmethod
    def _accept_invno(text: str) -> str | None:
        token = _clean_value(text.split()[0]) if text.split() else ""
        if INVNO_VALUE_RE.match(token) and re.search(r"\d", token) and not DATE_PATTERN.fullmatch(token):
            return token
        return None

    @staticmethod
    def _accept_date(text: str) -> str | None:
        m = DATE_PATTERN.search(text)
        return m.group(1) if m and parse_date(m.group(1)) else None

    @staticmethod
    def _accept_po(text: str) -> str | None:
        m = re.search(r"PO[\s\-/#]*\d{4}[\s\-/]*\d{3,5}", text, I)
        if m:
            return m.group(0)
        token = _clean_value(text.split()[0]) if text.split() else ""
        return token if PO_VALUE_RE.match(token) and re.search(r"\d", token) and not DATE_PATTERN.fullmatch(token) else None

    @staticmethod
    def _accept_amount(text: str) -> str | None:
        # Strip currency markers first: OCR often glues them on ("Rs.1,41,600.00"), and the '.'
        # in "Rs." would otherwise cut the leading digits off the amount (→ 41,600.00).
        cleaned = re.sub(r"₹|\bRs\.?|\bINR\b", " ", PERCENT_RE.sub(" ", text), flags=I)
        values = [m.group(0) for m in AMOUNT_PATTERN.finditer(cleaned) if to_decimal(m.group(0)) is not None]
        return values[-1] if values else None

    @staticmethod
    def _accept_text(text: str) -> str | None:
        t = _clean_value(text)
        return t if len(t) >= 2 else None

    # ---- amounts: always take the right-most amount on the label's row ---------------------
    def _amount(self, name: str) -> Candidate | None:
        hits = self._find_label(name)
        if hits:
            self.result.labels_seen.add(name)
        for label_item, m in hits:
            remainder = self._accept_amount(label_item.text[m.end():])
            right = [i for i in self._right_of(label_item) if self._accept_amount(i.text)]
            if right:
                value_item = right[-1]
                value = self._accept_amount(value_item.text)
            elif remainder:
                value_item, value = label_item, remainder
            else:
                continue
            evidence = label_item.text if value_item is label_item else f"{label_item.text} {value_item.text}"
            return Candidate(raw=value, evidence=evidence, page=value_item.page, bbox=value_item.bbox,
                             source_conf=value_item.conf, method_conf=0.92)
        return None

    # ---- specific fields --------------------------------------------------------------------
    def _gstins(self) -> None:
        found: list[tuple[str, TextItem]] = []
        for it in self.items:
            up = re.sub(r"\s+", "", it.text.upper())
            for g in GSTIN_RE.findall(up):
                found.append((g, it))
            lm = GSTIN_LABEL_RE.search(up)
            if lm and lm.group(2) not in [f for f, _ in found]:
                found.append((lm.group(2), it))  # label-anchored, possibly misread → validator will judge
        seen = set()
        for g, it in found:
            if g in seen:
                continue
            seen.add(g)
            is_buyer = g == self.buyer_gstin or self._near_buyer_label(it)
            key = "buyer_gstin" if is_buyer else "vendor_gstin"
            if key not in self.result.fields:
                self.result.fields[key] = Candidate(raw=g, evidence=it.text, page=it.page, bbox=it.bbox, source_conf=it.conf,
                                                    method_conf=0.95 if GSTIN_RE.search(g) else 0.8)

    def _near_buyer_label(self, item: TextItem) -> bool:
        for label_item, _ in self._find_label("buyer_name"):
            if label_item.page == item.page and 0 <= item.bbox[1] - label_item.bbox[1] < label_item.height * 8 and \
                    abs(item.bbox[0] - label_item.bbox[0]) < label_item.height * 4:
                return True
        return False

    def _vendor_name(self) -> None:
        first = self.pages[0]
        # The supplier's name sits in the vendor block, above the vendor's GSTIN. Anchoring on that
        # GSTIN stops values from the invoice-meta column (e.g. "Net 30 days") being picked.
        g = self.result.fields.get("vendor_gstin")
        limit_y = g.bbox[1] + 2 if g is not None and g.bbox and g.page == first.page else first.height * 0.3
        top = [it for it in first.items if it.bbox[1] < limit_y and len(it.text) >= 4 and not TITLE_RE.search(it.text.strip())
               and ":" not in it.text and sum(c.isdigit() for c in it.text) < 3 and "@" not in it.text
               and (not self.buyer_name or self.buyer_name.replace(" ", "") not in it.text.lower().replace(" ", ""))]
        if not top:
            return
        best = max(top, key=lambda i: (round(i.height), -i.bbox[1]))
        self.result.fields["vendor_name"] = Candidate(raw=best.text.strip(), evidence=best.text, page=best.page, bbox=best.bbox,
                                                      source_conf=best.conf, method_conf=0.8, how="largest text in header")

    def _currency(self) -> None:
        for it in self.items:
            m = re.search(r"₹|\bRs\.?|\bINR\b", it.text)
            if m:
                self.result.fields["currency"] = Candidate(raw="INR", evidence=it.text, page=it.page, bbox=it.bbox,
                                                           source_conf=it.conf, method_conf=0.9, how="currency marker")
                return

    def _line_items(self) -> None:
        n = 0
        for page_no, row in self.rows:
            text = re.sub(r"\s+", " ", row.text).strip()
            m = LINE_RE.match(text)
            if not m:
                continue
            qty, rate, amt = to_decimal(m["qty"]), to_decimal(m["rate"]), to_decimal(m["amt"])
            if qty is None or rate is None or amt is None:
                continue
            ok = abs(qty * rate - amt) <= 1
            n += 1
            self.result.lines.append(ParsedLine(
                line_no=n, description=m["desc"].strip(), hsn_sac=m["hsn"], quantity=m["qty"], uom=m["uom"] or m["uom2"],
                unit_price=m["rate"], line_total=m["amt"], evidence=row.text, page=page_no,
                conf=round(row.conf * (0.95 if ok else 0.6), 3), arithmetic_ok=ok))

    # ---- entry point --------------------------------------------------------------------------
    def parse(self) -> ParseResult:
        self.result = ParseResult()
        r = self.result
        for name, acceptor in (("invoice_number", self._accept_invno), ("invoice_date", self._accept_date),
                               ("due_date", self._accept_date), ("po_number", self._accept_po),
                               ("place_of_supply", self._accept_text), ("payment_terms", self._accept_text)):
            cand = self._labelled(name, acceptor)
            if cand:
                r.fields[name] = cand
        if "po_number" not in r.fields:  # an explicit PO-formatted token anywhere is still explicit evidence
            for it in self.items:
                m = re.search(r"\bPO[\s\-/#]*\d{4}[\s\-/]*\d{3,5}\b", it.text, I)
                if m:
                    r.fields["po_number"] = Candidate(raw=m.group(0), evidence=it.text, page=it.page, bbox=it.bbox,
                                                      source_conf=it.conf, method_conf=0.85, how="PO-formatted token")
                    break
        buyer = self._labelled("buyer_name", lambda t: t if len(t) > 3 and not re.search(r"gstin|state|code", t, I) else None, 0.85)
        if buyer:
            r.fields["buyer_name"] = buyer
        for name in AMOUNT_FIELDS:
            cand = self._amount(name)
            if cand:
                r.fields[name] = cand
        self._gstins()
        self._vendor_name()
        self._currency()
        self._line_items()
        text = " ".join(i.text for i in self.items).lower()
        r.is_invoice_like = bool(re.search(r"invoice|bill\s*no", text)) and ("grand_total" in r.fields or bool(r.lines))
        return r


def label_present(field_name: str, pages: list[PageText]) -> bool:
    """True if the document prints a label for this field (used to tell 'absent' from 'unreadable')."""
    patterns = LABELS.get(field_name)
    if field_name == "vendor_gstin":
        patterns = [re.compile(r"gstin", I)]
    if not patterns:
        return False
    return any(p.search(it.text) for p in patterns for page in pages for it in page.items)
