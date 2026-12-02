"""Stages 2 & 3 — document quality assessment and text extraction with a bounded recovery ladder.

    native PDF text (if a usable text layer exists)
      → OCR on the page as received
      → OCR after enhancement (deskew, upscale, denoise, CLAHE, sharpen)
      → OCR after enhancement + adaptive threshold
      → alternate OCR engine (Tesseract) if installed
    best attempt wins; if even the best is below the readability threshold → UNREADABLE.

The ladder stops as soon as an attempt is clearly good, never exceeds `ocr.max_attempts`, and
every attempt (including failures) is returned so it can be stored and shown.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Callable

from app.core.config import get_settings
from app.services import ocr
from app.services.document_quality import PageQuality, assess_image_page, assess_text_page
from app.services.image_preprocessing import deskew, enhance, enhance_for_low_memory, to_gray
from app.services.pdf_extractor import embedded_image_dpi, load_image, native_pages, render_page
from app.services.text_layout import PageText

log = logging.getLogger("apnexus.text")

RENDER_DPI = 200
MIN_READABLE_CHARS = 150
MIN_TEXT_LAYER_CHARS = 40
_KEYWORDS = [r"invoice|bill\s*no", r"gstin|gst", r"total", r"date|dated", r"qty|quantity", r"rate|price",
             r"amount", r"hsn|sac", r"tax|cgst|sgst|igst", r"bill\s*to|buyer|billed"]
# Latin letters/digits/punctuation only: the OCR model also knows CJK, and garbage on a bad scan
# often comes out as CJK characters — those must not count as "word-like".
_WORDLIKE = re.compile(r"^[A-Za-z0-9.,:;/()#@&%₹+\-'\"]+$")


def text_quality(pages: list[PageText]) -> tuple[float, dict]:
    """0–1 readability score.

    quality = 0.45·confidence + 0.20·word-likeness + 0.35·invoice-vocabulary, then scaled by
    volume (chars / 150, capped at 1). Scaling — not adding — volume means ten confidently-read
    characters on an otherwise illegible page can never look "readable".
    """
    text = "\n".join(p.text for p in pages)
    tokens = text.split()
    chars = sum(len(t) for t in tokens)
    if not tokens:
        return 0.0, {"chars": 0, "confidence": 0.0, "wordlike": 0.0, "keywords": 0.0, "volume": 0.0}
    total_len = sum(len(i.text) for p in pages for i in p.items) or 1
    conf = sum(i.conf * len(i.text) for p in pages for i in p.items) / total_len
    wordlike = sum(1 for t in tokens if _WORDLIKE.match(t) and sum(c.isalnum() for c in t) >= 0.6 * len(t)) / len(tokens)
    lowered = text.lower()
    keywords = min(sum(1 for k in _KEYWORDS if re.search(k, lowered)) / 6, 1.0)
    volume = min(chars / MIN_READABLE_CHARS, 1.0)
    score = (0.45 * conf + 0.2 * wordlike + 0.35 * keywords) * volume
    return round(score, 3), {"chars": chars, "confidence": round(conf, 3), "wordlike": round(wordlike, 3),
                             "keywords": round(keywords, 3), "volume": round(volume, 3)}


@dataclass
class DocumentAssessment:
    kind: str
    quality: list[PageQuality]
    native: list[PageText]                       # text-layer pages that are usable as-is
    ocr_pages: list[tuple[int, float | None]]     # (page, effective dpi) needing OCR
    page_count: int
    content: bytes = field(repr=False)

    def summary(self) -> str:
        if not self.ocr_pages:
            return f"{self.page_count} page(s) with a usable text layer — no OCR needed"
        grades = {q.grade for q in self.quality if q.source == "image"}
        issues = sorted({i.split(" (")[0] for q in self.quality for i in q.issues})
        worst = "poor" if "poor" in grades else ("fair" if "fair" in grades else "good")
        base = f"{len(self.ocr_pages)} scanned page(s), image quality {worst}"
        return base + (f": {', '.join(issues)}" if issues else "")


def assess_document(content: bytes, kind: str, *, min_blur: float, min_dpi: int) -> DocumentAssessment:
    quality: list[PageQuality] = []
    native_ok: list[PageText] = []
    ocr_page_numbers: list[int] = []
    if kind == "pdf":
        for p in native_pages(content):
            chars = sum(len(i.text) for i in p.items)
            if chars >= MIN_TEXT_LAYER_CHARS:
                quality.append(assess_text_page(p.page, chars))
                native_ok.append(p)
            else:
                ocr_page_numbers.append(p.page)
        ocr_pages: list[tuple[int, float | None]] = []
        for n in ocr_page_numbers:
            src_dpi = embedded_image_dpi(content, n)
            dpi = min(src_dpi, RENDER_DPI) if src_dpi else RENDER_DPI
            image = render_page(content, n, RENDER_DPI)
            quality.append(assess_image_page(n, image, dpi, min_blur=min_blur, min_dpi=min_dpi))
            ocr_pages.append((n, dpi))
            del image
        page_count = len(native_ok) + len(ocr_page_numbers)
    else:
        image, dpi = load_image(content)
        quality.append(assess_image_page(1, image, dpi, min_blur=min_blur, min_dpi=min_dpi))
        ocr_pages = [(1, dpi)]
        page_count = 1
        del image
    quality.sort(key=lambda q: q.page)
    return DocumentAssessment(kind, quality, native_ok, ocr_pages, page_count, content)


@dataclass
class Attempt:
    attempt_no: int
    method: str
    engine: str | None
    preprocessing: list[str]
    pages: list[PageText]
    score: float
    components: dict
    detected_regions: int
    duration_ms: int
    error: str | None = None

    @property
    def success(self) -> bool:
        return self.error is None and bool(self.pages)

    @property
    def text(self) -> str:
        return "\n\n".join(p.text for p in self.pages)


@dataclass
class TextExtractionResult:
    attempts: list[Attempt]
    best: Attempt | None
    readable: bool
    verdict: str  # readable | unreadable | no_text_content
    threshold: float
    notes: list[str] = field(default_factory=list)


def _ocr_pages(assessment: DocumentAssessment, transform, engine) -> tuple[list[PageText], list[str], int]:
    pages, steps, regions = [], [], 0
    for page_no, dpi in assessment.ocr_pages:
        if assessment.kind == "pdf":
            img = render_page(assessment.content, page_no, RENDER_DPI)
        else:
            img, dpi = load_image(assessment.content)
        prepared, applied = transform(img, dpi)
        out = engine.recognize(prepared, page=page_no)
        regions += out.detected_regions
        steps = applied
        pages.append(PageText(page=page_no, items=out.items, width=out.width, height=out.height, source="ocr"))
        del img, prepared, out
    return pages, steps, regions


def extract_text(assessment: DocumentAssessment, *, threshold: float, max_attempts: int,
                 on_attempt: Callable[[Attempt], None] | None = None) -> TextExtractionResult:
    attempts: list[Attempt] = []
    notes: list[str] = []

    def record(a: Attempt) -> Attempt:
        attempts.append(a)
        if on_attempt:
            on_attempt(a)
        return a

    native = assessment.native
    if native:
        t0 = time.perf_counter()
        score, comp = text_quality(native)
        a = record(Attempt(1, "pdf_text", "pymupdf", [], native, score, comp, sum(len(p.items) for p in native),
                           int((time.perf_counter() - t0) * 1000)))
        if not assessment.ocr_pages:
            if score >= threshold:
                return TextExtractionResult(attempts, a, True, "readable", threshold)
            notes.append("Text layer present but its quality is low (possible broken font encoding).")

    if not assessment.ocr_pages:
        best = attempts[0] if attempts else None
        verdict = "readable" if best and best.score >= threshold else "unreadable"
        return TextExtractionResult(attempts, best, verdict == "readable", verdict, threshold, notes)
    settings = get_settings()
    low_memory = settings.ocr_engine == "tesseract"
    engines = (ocr.ALTERNATE,) if low_memory else (ocr.PRIMARY, ocr.ALTERNATE)
    if not any(engine.available() for engine in engines):
        notes.append("No OCR engine installed — scanned pages cannot be read.")
        return TextExtractionResult(attempts, None, False, "unreadable", threshold, notes)

    def straighten(img, dpi):
        # Deskew even on the first attempt: on an A4 scan 1.4° of skew is ~40 px of vertical drift
        # across the page — more than a text line — which splits table rows apart in layout grouping.
        gray, angle = deskew(to_gray(img))
        return gray, ["grayscale"] + ([f"deskew({-angle:+.1f}°)"] if angle else [])

    if low_memory:
        ladder: list[tuple[str, Callable, object]] = [
            ("ocr_raw", straighten, ocr.ALTERNATE),
            ("ocr_enhanced", lambda img, _dpi: enhance_for_low_memory(img), ocr.ALTERNATE),
            ("ocr_binarized", lambda img, _dpi: enhance_for_low_memory(img, binarize_output=True), ocr.ALTERNATE),
        ]
    else:
        ladder = [
            ("ocr_raw", straighten, ocr.PRIMARY),
            ("ocr_enhanced", lambda img, dpi: enhance(img, dpi), ocr.PRIMARY),
            ("ocr_binarized", lambda img, dpi: enhance(img, dpi, binarize_output=True), ocr.PRIMARY),
            ("ocr_alt_engine", lambda img, dpi: enhance(img, dpi), ocr.ALTERNATE),
        ]
    for method, transform, engine in ladder:
        if len(attempts) >= max_attempts:
            notes.append(f"Stopped after {max_attempts} attempts (configured limit).")
            break
        if not engine.available():
            notes.append(f"{method}: {engine.name} not installed — skipped.")
            continue
        t0 = time.perf_counter()
        try:
            pages, steps, regions = _ocr_pages(assessment, transform, engine)
            all_pages = sorted(native + pages, key=lambda p: p.page)
            score, comp = text_quality(all_pages)
            a = record(Attempt(len(attempts) + 1, method, engine.name, steps, all_pages, score, comp, regions,
                               int((time.perf_counter() - t0) * 1000)))
        except Exception as exc:  # an engine failure is an attempt outcome, not a crash
            log.exception("OCR attempt failed")
            record(Attempt(len(attempts) + 1, method, engine.name, [], [], 0.0, {}, 0,
                           int((time.perf_counter() - t0) * 1000), error=str(exc)))
            continue
        if a.score >= threshold and a.components.get("confidence", 0) >= 0.9:
            break  # clearly good — no need to keep trying

    ok = [a for a in attempts if a.success and a.method != "pdf_text"] or [a for a in attempts if a.success]
    best = max(ok, key=lambda a: a.score) if ok else None
    if best and best.score >= threshold:
        return TextExtractionResult(attempts, best, True, "readable", threshold, notes)

    # Distinguish "a document we can't read" (→ PENDING, ask for a better copy) from
    # "not a document at all" (→ upload rejected). Region counts are unreliable (thresholding turns
    # photo texture into fake regions); the white-paper ratio is not: ~0.95+ for any printed page,
    # even an illegible one, vs ~0.02 for a photo.
    image_q = [q for q in assessment.quality if q.source == "image"]
    paperlike = any((q.paper_ratio or 0) >= 0.5 for q in image_q)
    best_chars = best.components.get("chars", 0) if best else 0
    if image_q and not paperlike and best_chars < MIN_READABLE_CHARS and not native:
        notes.append("Image does not look like a paper document (little white background) and contains no readable text.")
        return TextExtractionResult(attempts, best, False, "no_text_content", threshold, notes)
    return TextExtractionResult(attempts, best, False, "unreadable", threshold, notes)
