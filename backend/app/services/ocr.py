"""OCR engines behind one interface.

* RapidOCR — PaddleOCR (PP-OCR) detection + recognition models on ONNX Runtime. Primary engine:
  pip-installable, CPU-only, no PaddlePaddle dependency.
* Tesseract — alternative engine, used only when the `tesseract` binary is installed
  (it is in the Docker image). Reported as "unavailable" otherwise — never silently faked.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import threading
from dataclasses import dataclass
from typing import Protocol

import cv2
import numpy as np

from app.services.text_layout import TextItem

log = logging.getLogger("apnexus.ocr")


@dataclass
class OcrOutput:
    engine: str
    items: list[TextItem]
    width: int
    height: int
    detected_regions: int

    @property
    def mean_conf(self) -> float:
        total = sum(len(i.text) for i in self.items) or 1
        return sum(i.conf * len(i.text) for i in self.items) / total if self.items else 0.0


class OcrEngine(Protocol):
    name: str

    def available(self) -> bool: ...

    def recognize(self, img: np.ndarray, page: int = 1) -> OcrOutput: ...


class RapidOcrEngine:
    name = "rapidocr(pp-ocr/onnx)"
    _instance = None
    _lock = threading.Lock()

    def available(self) -> bool:
        try:
            import rapidocr_onnxruntime  # noqa: F401
            return True
        except ImportError:
            return False

    def _engine(self):
        with RapidOcrEngine._lock:  # model load is slow and not thread-safe; share one instance
            if RapidOcrEngine._instance is None:
                from rapidocr_onnxruntime import RapidOCR

                RapidOcrEngine._instance = RapidOCR()
            return RapidOcrEngine._instance

    def recognize(self, img: np.ndarray, page: int = 1) -> OcrOutput:
        bgr = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR) if img.ndim == 2 else img
        engine = self._engine()
        with RapidOcrEngine._lock:  # onnxruntime sessions are shared; serialise calls
            result, _ = engine(bgr)
        items: list[TextItem] = []
        for box, text, score in result or []:
            text = (text or "").strip()
            if not text:
                continue
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            items.append(TextItem(text=text, bbox=(min(xs), min(ys), max(xs), max(ys)), conf=float(score), page=page))
        h, w = bgr.shape[:2]
        return OcrOutput(engine=self.name, items=items, width=w, height=h, detected_regions=len(result or []))


class TesseractEngine:
    name = "tesseract"

    def available(self) -> bool:
        return shutil.which("tesseract") is not None

    def recognize(self, img: np.ndarray, page: int = 1) -> OcrOutput:
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            raise RuntimeError("could not encode image for tesseract")
        proc = subprocess.run(["tesseract", "stdin", "stdout", "--psm", "6", "tsv"], input=buf.tobytes(),
                              capture_output=True, timeout=120, check=True)
        lines: dict[tuple, list] = {}
        for row in proc.stdout.decode("utf-8", "ignore").splitlines()[1:]:
            parts = row.split("\t")
            if len(parts) != 12 or not parts[11].strip() or parts[10] == "-1":
                continue
            key = (parts[2], parts[3], parts[4])  # block, paragraph, line
            lines.setdefault(key, []).append(parts)
        items = []
        for words in lines.values():
            x0 = min(int(w[6]) for w in words)
            y0 = min(int(w[7]) for w in words)
            x1 = max(int(w[6]) + int(w[8]) for w in words)
            y1 = max(int(w[7]) + int(w[9]) for w in words)
            conf = sum(float(w[10]) for w in words) / len(words) / 100
            items.append(TextItem(text=" ".join(w[11] for w in words), bbox=(x0, y0, x1, y1), conf=conf, page=page))
        h, w = img.shape[:2]
        return OcrOutput(engine=self.name, items=items, width=w, height=h, detected_regions=len(items))


PRIMARY = RapidOcrEngine()
ALTERNATE = TesseractEngine()


def warm_up() -> None:
    """Load OCR models at startup so the first demo upload isn't slow."""
    if PRIMARY.available():
        PRIMARY.recognize(np.full((64, 256, 3), 255, np.uint8))
