"""Freed memory is handed back to the OS after every job (keeps a 512 MB instance from creeping up)."""
from __future__ import annotations

import pytest

from app.core import memory
from app.core.config import get_settings
from app.workflow import runner


def test_release_memory_is_safe_on_every_platform():
    memory.release_memory()  # glibc: malloc_trim; elsewhere: gc only — must never raise


@pytest.mark.parametrize("fails", [False, True])
def test_memory_released_after_each_job_even_when_it_fails(monkeypatch, fails):
    calls = []

    def fake_run_job(job_id):
        calls.append(("run", job_id))
        if fails:
            raise RuntimeError("boom")

    monkeypatch.setattr(runner, "run_job", fake_run_job)
    monkeypatch.setattr(runner, "release_memory", lambda: calls.append(("release", None)))
    monkeypatch.setattr(get_settings(), "process_inline", True)
    if fails:
        with pytest.raises(RuntimeError):
            runner.submit("job-1")
    else:
        runner.submit("job-1")
    assert calls == [("run", "job-1"), ("release", None)]


# MuPDF keeps every decoded page image in a process-wide cache (measured: +35 MB per scanned page, never
# released). Each render opens the PDF afresh, so the cache is never reused; it is emptied after every render.
def _count_empties(monkeypatch):
    calls = []
    monkeypatch.setattr(memory, "empty_pdf_cache", lambda: calls.append(1))
    return calls


def test_release_memory_empties_the_pdf_cache(monkeypatch):
    calls = _count_empties(monkeypatch)
    memory.release_memory()
    assert calls == [1]


def test_pdf_cache_emptied_after_each_rendered_page(monkeypatch, files):
    from app.services import pdf_extractor

    calls = _count_empties(monkeypatch)
    pdf_extractor.render_page(files["scanned_pdf"], 1, dpi=50)
    assert calls == [1]


def test_pdf_cache_emptied_after_each_validated_page(monkeypatch):
    import fitz

    from app.services.ingestion import validate_file

    doc = fitz.open()
    for _ in range(3):
        doc.new_page().insert_text((72, 72), "Invoice INV-1 total 100.00")
    calls = _count_empties(monkeypatch)
    assert validate_file("inv.pdf", doc.tobytes(), max_bytes=10**7, max_pages=10).accepted
    assert len(calls) == 3


def test_empty_pdf_cache_runs():
    memory.empty_pdf_cache()
