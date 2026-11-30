"""Stage 2 — document quality assessment (per page).

Metrics are computed on a normalised width so thresholds mean the same thing for a 150-DPI
fax and a 600-DPI scan. The report drives the recovery strategy and is shown to reviewers.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

import cv2
import numpy as np

from app.services.image_preprocessing import A4_WIDTH_IN, estimate_noise, estimate_skew, to_gray

NORM_WIDTH = 1600


@dataclass
class PageQuality:
    page: int
    source: str  # text_layer | image
    width_px: int | None = None
    height_px: int | None = None
    dpi: float | None = None
    blur_score: float | None = None      # variance of Laplacian (higher = sharper)
    contrast: float | None = None        # grey-level std
    noise: float | None = None
    skew_deg: float | None = None
    ink_ratio: float | None = None       # fraction of dark pixels
    paper_ratio: float | None = None     # fraction of near-white pixels (documents ≫ photos)
    text_chars: int | None = None
    grade: str = "good"                  # good | fair | poor
    issues: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in asdict(self).items()}


def assess_text_page(page: int, text_chars: int) -> PageQuality:
    q = PageQuality(page=page, source="text_layer", text_chars=text_chars)
    if text_chars < 40:
        q.grade, q.issues = "poor", ["Text layer is nearly empty"]
    return q


def assess_image_page(page: int, img: np.ndarray, dpi: float | None, *, min_blur: float, min_dpi: int) -> PageQuality:
    gray = to_gray(img)
    h, w = gray.shape
    eff_dpi = dpi or w / A4_WIDTH_IN
    scale = NORM_WIDTH / w
    norm = cv2.resize(gray, (NORM_WIDTH, int(h * scale)), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    # Median filter first: sensor/JPEG noise inflates Laplacian variance and would make a
    # grainy, out-of-focus scan look "sharp".
    blur = float(cv2.Laplacian(cv2.medianBlur(norm, 5), cv2.CV_64F).var())
    contrast = float(norm.std())
    noise = estimate_noise(norm)
    skew = estimate_skew(norm)
    ink = float((norm < 128).mean())
    paper = float((norm > 190).mean())

    q = PageQuality(page=page, source="image", width_px=w, height_px=h, dpi=round(eff_dpi, 1), blur_score=round(blur, 1),
                    contrast=round(contrast, 1), noise=round(noise, 1), skew_deg=skew, ink_ratio=round(ink, 4),
                    paper_ratio=round(paper, 3))
    issues: list[str] = []
    if eff_dpi < min_dpi:
        issues.append(f"Low resolution (~{eff_dpi:.0f} DPI)")
    if blur < min_blur:
        issues.append(f"Blurry (sharpness {blur:.0f} < {min_blur:.0f})")
    if contrast < 35:
        issues.append(f"Low contrast ({contrast:.0f})")
    if noise > 12:
        issues.append(f"Noisy (σ≈{noise:.0f})")
    if abs(skew) >= 0.5:
        issues.append(f"Skewed {skew:+.1f}°")
    if ink < 0.002:
        issues.append("Almost no visible content")
    q.issues = issues
    severe = sum(1 for i in issues if i.startswith(("Blurry", "Low contrast", "Almost no")))
    q.grade = "poor" if severe or len(issues) >= 3 else ("fair" if issues else "good")
    return q
