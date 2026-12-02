"""Native PDF text extraction and page rasterisation (PyMuPDF)."""
from __future__ import annotations

import io

import cv2
import fitz
import numpy as np
from PIL import Image, ImageOps

from app.core import memory
from app.services.text_layout import PageText, TextItem


def native_pages(pdf_bytes: bytes) -> list[PageText]:
    """Phrase-level text with positions from the PDF text layer (one PageText per page)."""
    pages: list[PageText] = []
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        for index, page in enumerate(doc, start=1):
            items: list[TextItem] = []
            for block in page.get_text("dict").get("blocks", []):
                for line in block.get("lines", []):
                    text = " ".join(s["text"] for s in line.get("spans", [])).strip()
                    if text:
                        items.append(TextItem(text=text, bbox=tuple(line["bbox"]), conf=1.0, page=index))
            pages.append(PageText(page=index, items=items, width=page.rect.width, height=page.rect.height, source="pdf_text"))
    return pages


def embedded_image_dpi(pdf_bytes: bytes, page_no: int) -> float | None:
    """Effective resolution of the largest image on a scanned page."""
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        page = doc[page_no - 1]
        best = None
        for img in page.get_images(full=True):
            xref = img[0]
            rects = page.get_image_rects(xref)
            if not rects:
                continue
            rect = max(rects, key=lambda r: r.width * r.height)
            if rect.width <= 0:
                continue
            dpi = img[2] / (rect.width / 72)
            best = max(best or 0, dpi)
        return best


def render_page(pdf_bytes: bytes, page_no: int, dpi: int = 200) -> np.ndarray:
    """Rasterise one page to a BGR image."""
    try:
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            pix = doc[page_no - 1].get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False)
            arr = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
            return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    finally:
        memory.empty_pdf_cache()  # the decoded page image would otherwise stay cached (see app/core/memory.py)


def load_image(data: bytes) -> tuple[np.ndarray, float | None]:
    """Decode an uploaded image (respecting EXIF orientation). Returns (BGR image, dpi or None)."""
    with Image.open(io.BytesIO(data)) as im:
        im = ImageOps.exif_transpose(im)
        dpi = im.info.get("dpi")
        rgb = np.array(im.convert("RGB"))
    dpi_val = float(dpi[0]) if dpi and dpi[0] and dpi[0] > 1 else None
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), dpi_val


def page_count(pdf_bytes: bytes) -> int:
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        return doc.page_count
