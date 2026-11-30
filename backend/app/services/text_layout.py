"""Positioned text — the common representation for native PDF text and OCR output.

A `TextItem` is a phrase with a bounding box and a confidence (1.0 for native PDF text, the
engine score for OCR). Items are grouped into visual `rows`, which keeps table rows together
even when the source emits each cell separately. Keeping positions lets us
(a) find a value next to/below its label regardless of layout, and
(b) store *where* each extracted value came from (evidence for reviewers).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median


@dataclass
class TextItem:
    text: str
    bbox: tuple[float, float, float, float]  # x0, y0, x1, y1 (page units: points or pixels)
    conf: float = 1.0
    page: int = 1

    @property
    def cx(self) -> float:
        return (self.bbox[0] + self.bbox[2]) / 2

    @property
    def cy(self) -> float:
        return (self.bbox[1] + self.bbox[3]) / 2

    @property
    def height(self) -> float:
        return max(self.bbox[3] - self.bbox[1], 1.0)


@dataclass
class Row:
    items: list[TextItem]

    @property
    def text(self) -> str:
        parts: list[str] = []
        prev: TextItem | None = None
        for it in self.items:
            if prev is not None:
                gap = it.bbox[0] - prev.bbox[2]
                parts.append("   " if gap > prev.height * 1.5 else " ")
            parts.append(it.text)
            prev = it
        return "".join(parts)

    @property
    def y(self) -> float:
        return median(i.cy for i in self.items)

    @property
    def conf(self) -> float:
        total = sum(len(i.text) for i in self.items) or 1
        return sum(i.conf * len(i.text) for i in self.items) / total


@dataclass
class PageText:
    page: int
    items: list[TextItem]
    width: float
    height: float
    source: str  # pdf_text | ocr
    rows: list[Row] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.rows:
            self.rows = group_rows(self.items)

    @property
    def text(self) -> str:
        return "\n".join(r.text for r in self.rows)

    @property
    def mean_conf(self) -> float:
        total = sum(len(i.text) for i in self.items) or 1
        return sum(i.conf * len(i.text) for i in self.items) / total if self.items else 0.0


def group_rows(items: list[TextItem]) -> list[Row]:
    """Cluster items into visual rows by vertical overlap, then order each row left→right."""
    if not items:
        return []
    ordered = sorted(items, key=lambda i: (i.cy, i.bbox[0]))
    rows: list[list[TextItem]] = []
    for it in ordered:
        placed = False
        for row in reversed(rows[-3:]):  # only nearby rows can overlap
            ref_y = median(r.cy for r in row)
            ref_h = median(r.height for r in row)
            if abs(it.cy - ref_y) <= 0.55 * min(ref_h, it.height):
                row.append(it)
                placed = True
                break
        if not placed:
            rows.append([it])
    out = [Row(sorted(r, key=lambda i: i.bbox[0])) for r in rows]
    return sorted(out, key=lambda r: r.y)


def document_text(pages: list[PageText]) -> str:
    return "\n\n".join(f"--- page {p.page} ---\n{p.text}" if len(pages) > 1 else p.text for p in pages)
