"""Hand freed memory back to the operating system after heavy work.

Python's allocator and glibc keep freed heap pages for reuse, so after an OCR job (page images, OpenCV buffers)
the process stays at its peak size. On a small instance (Render Free: 512 MB) that baseline creeps up job by job.
`malloc_trim(0)` returns the free pages; on non-glibc platforms only the garbage collector runs.
"""
from __future__ import annotations

import ctypes
import gc
import logging
import sys

log = logging.getLogger("apnexus.memory")

_libc = None
if sys.platform.startswith("linux"):
    try:
        _libc = ctypes.CDLL("libc.so.6")
        _libc.malloc_trim.argtypes = [ctypes.c_size_t]
    except (OSError, AttributeError):  # musl or unusual libc: no malloc_trim
        _libc = None


def empty_pdf_cache() -> None:
    """Drop MuPDF's process-wide cache of decoded images. Measured on a scanned A4 page: +35 MB per job that
    was never released, and a 10-page scan held every page at once. Each render opens the PDF afresh, so the
    cache is never reused and emptying it costs nothing."""
    try:
        import fitz

        fitz.TOOLS.store_shrink(100)
    except Exception:
        log.exception("could not empty the PDF cache")


def release_memory() -> None:
    empty_pdf_cache()
    try:
        gc.collect()
        if _libc is not None:
            _libc.malloc_trim(0)
    except Exception:  # never let housekeeping fail a job
        log.exception("memory release failed")
