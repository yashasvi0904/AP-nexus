"""OpenCV preprocessing for scanned / photographed invoices.

Each function is small and named so the steps applied are recorded on the extraction attempt
("grayscale, deskew(-1.4°), upscale(x1.5), denoise, clahe, sharpen") and shown to reviewers.
"""
from __future__ import annotations

import cv2
import numpy as np

A4_WIDTH_IN = 8.27
TARGET_DPI = 250


def to_gray(img: np.ndarray) -> np.ndarray:
    return img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def estimate_skew(gray: np.ndarray) -> float:
    """Skew angle in degrees via projection-profile search (text rows give sharp row-sum peaks)."""
    h, w = gray.shape
    scale = 900 / max(w, 1)
    small = cv2.resize(gray, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA) if scale < 1 else gray
    _, binary = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    if binary.mean() < 0.5:  # essentially blank
        return 0.0
    sh, sw = binary.shape
    center = (sw / 2, sh / 2)

    def score(angle: float) -> float:
        m = cv2.getRotationMatrix2D(center, angle, 1.0)
        rotated = cv2.warpAffine(binary, m, (sw, sh), flags=cv2.INTER_NEAREST, borderValue=0)
        return float(np.var(rotated.sum(axis=1, dtype=np.float64)))

    best = max(np.arange(-10, 10.01, 1.0), key=score)
    best = max(np.arange(best - 1, best + 1.01, 0.1), key=score)
    # warpAffine with +angle rotates counter-clockwise; the page skew is the opposite
    return float(round(-best, 2))


def rotate(img: np.ndarray, angle_deg: float) -> np.ndarray:
    """Rotate by `angle_deg` (counter-clockwise positive) on a white background, keeping the full page."""
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle_deg, 1.0)
    cos, sin = abs(m[0, 0]), abs(m[0, 1])
    nw, nh = int(h * sin + w * cos), int(h * cos + w * sin)
    m[0, 2] += nw / 2 - w / 2
    m[1, 2] += nh / 2 - h / 2
    border = 255 if img.ndim == 2 else (255, 255, 255)
    return cv2.warpAffine(img, m, (nw, nh), flags=cv2.INTER_CUBIC, borderValue=border)


def deskew(gray: np.ndarray, skew: float | None = None) -> tuple[np.ndarray, float]:
    angle = estimate_skew(gray) if skew is None else skew
    if abs(angle) < 0.3:
        return gray, 0.0
    return rotate(gray, -angle), angle


def upscale_if_low_res(gray: np.ndarray, dpi: float | None) -> tuple[np.ndarray, float]:
    effective = dpi or gray.shape[1] / A4_WIDTH_IN
    if effective >= TARGET_DPI * 0.8:
        return gray, 1.0
    factor = min(TARGET_DPI / max(effective, 1), 3.0)
    return cv2.resize(gray, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC), round(factor, 2)


def denoise(gray: np.ndarray, noise_sigma: float) -> np.ndarray:
    strength = float(np.clip(noise_sigma * 1.2, 5, 25))
    return cv2.fastNlMeansDenoising(gray, None, h=strength, templateWindowSize=7, searchWindowSize=15)


def clahe(gray: np.ndarray) -> np.ndarray:
    return cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)


def sharpen(gray: np.ndarray) -> np.ndarray:
    blur = cv2.GaussianBlur(gray, (0, 0), 1.2)
    return cv2.addWeighted(gray, 1.6, blur, -0.6, 0)


def binarize(gray: np.ndarray) -> np.ndarray:
    return cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 12)


def estimate_noise(gray: np.ndarray) -> float:
    """Rough noise sigma: residual between the image and a median-filtered copy."""
    return float(np.std(gray.astype(np.int16) - cv2.medianBlur(gray, 3).astype(np.int16)))


def enhance(img: np.ndarray, dpi: float | None, *, binarize_output: bool = False) -> tuple[np.ndarray, list[str]]:
    """Full recovery pipeline. Returns (image ready for OCR, list of steps applied)."""
    steps: list[str] = ["grayscale"]
    gray = to_gray(img)
    gray, angle = deskew(gray)
    if angle:
        steps.append(f"deskew({-angle:+.1f}°)")
    gray, factor = upscale_if_low_res(gray, dpi)
    if factor != 1.0:
        steps.append(f"upscale(x{factor})")
    noise = estimate_noise(gray)
    if noise > 4:
        gray = denoise(gray, noise)
        steps.append(f"denoise(σ≈{noise:.0f})")
    gray = clahe(gray)
    steps.append("contrast(CLAHE)")
    gray = sharpen(gray)
    steps.append("sharpen")
    if binarize_output:
        gray = binarize(gray)
        steps.append("adaptive-threshold")
    return gray, steps


def enhance_for_low_memory(img: np.ndarray, *, binarize_output: bool = False) -> tuple[np.ndarray, list[str]]:
    """Apply contrast and optional thresholding without costly denoising or upscaling."""
    steps = ["grayscale"]
    gray, angle = deskew(to_gray(img))
    if angle:
        steps.append(f"deskew({-angle:+.1f}°)")
    gray = clahe(gray)
    steps.append("contrast(CLAHE)")
    if binarize_output:
        gray = binarize(gray)
        steps.append("adaptive-threshold")
    return gray, steps
