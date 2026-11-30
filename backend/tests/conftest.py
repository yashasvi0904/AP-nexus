from __future__ import annotations

import io
import os
import tempfile
from pathlib import Path

# Must be set before any app module reads settings.
_SESSION_TMP = Path(tempfile.mkdtemp(prefix="apnexus-tests-"))
os.environ["APN_ENVIRONMENT"] = "test"
os.environ["APN_LOG_JSON"] = "false"
os.environ["APN_LOG_LEVEL"] = "WARNING"
os.environ["APN_DATABASE_URL"] = f"sqlite:///{(_SESSION_TMP / 'import.db').as_posix()}"
os.environ["APN_STORAGE_DIR"] = str(_SESSION_TMP / "storage")
# Phase 2: run the pipeline synchronously, never call external LLMs from tests, skip OCR warm-up.
os.environ["APN_PROCESS_INLINE"] = "true"
os.environ["APN_LLM_PROVIDER"] = "offline"
os.environ["APN_LLM_FALLBACKS"] = ""
os.environ["APN_WARM_UP_OCR"] = "false"

import fitz  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.session import SessionLocal, init_engine  # noqa: E402
from app.llm.router import reset_router  # noqa: E402
from app.seed.loader import seed_master_data  # noqa: E402

ADMIN = {"X-User-Token": "dev-admin-token"}
CLERK = {"X-User-Token": "dev-clerk-token"}
VIEWER = {"X-User-Token": "dev-auditor-token"}


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    monkeypatch.setenv("APN_DATABASE_URL", f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    monkeypatch.setenv("APN_STORAGE_DIR", str(tmp_path / "storage"))
    get_settings.cache_clear()
    reset_router()
    settings = get_settings()
    settings.ensure_dirs()
    engine = init_engine(settings.database_url)
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        seed_master_data(db, settings.data_dir)
    yield settings
    engine.dispose()
    get_settings.cache_clear()


@pytest.fixture
def db(app_env):
    from app.db.session import ReadSession

    with ReadSession() as session:  # deferred: a test holding it open never blocks the API it calls
        yield session


@pytest.fixture
def client(app_env):
    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


# ---- Synthetic test files ---------------------------------------------------------------
INVOICE_TEXT = (
    "TAX INVOICE\nSahyadri Office Supplies Pvt Ltd\nGSTIN: 29AAKCS4821M1ZS\n"
    "Invoice No: SOS/26-27/1142    Date: 14-11-2026\nPO Ref: PO-2026-0101\n"
    "A4 Copier Paper 75 GSM   200 x 245.00 = 49,000.00\nGrand Total: 84,134.00"
)


def make_text_pdf(text: str = INVOICE_TEXT, pages: int = 1) -> bytes:
    doc = fitz.open()
    for _ in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((50, 72), text, fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


def make_image(fmt: str = "PNG", blank: bool = False, size=(1240, 1754)) -> bytes:
    img = Image.new("RGB", size, "white")
    if not blank:
        draw = ImageDraw.Draw(img)
        for i, line in enumerate(INVOICE_TEXT.splitlines()):
            draw.text((80, 100 + i * 40), line, fill="black")
        draw.rectangle((70, 90, 1100, 420), outline="black", width=3)
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def make_scanned_pdf() -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=make_image("PNG"))
    data = doc.tobytes()
    doc.close()
    return data


def make_encrypted_pdf() -> bytes:
    doc = fitz.open(stream=make_text_pdf(), filetype="pdf")
    data = doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="vendor123", owner_pw="owner456")
    doc.close()
    return data


def make_blank_pdf() -> bytes:
    doc = fitz.open()
    doc.new_page()
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture
def files():
    return {
        "text_pdf": make_text_pdf(),
        "scanned_pdf": make_scanned_pdf(),
        "png": make_image("PNG"),
        "jpeg": make_image("JPEG"),
        "encrypted_pdf": make_encrypted_pdf(),
        "blank_pdf": make_blank_pdf(),
        "blank_png": make_image("PNG", blank=True),
        "corrupted_pdf": b"%PDF-1.7\n" + os.urandom(4096),
        "truncated_jpeg": make_image("JPEG")[:3000],
        "docx_as_pdf": b"PK\x03\x04" + b"\x14\x00\x06\x00" + b"[Content_Types].xml" + os.urandom(512),
        "exe_as_pdf": b"MZ\x90\x00" + os.urandom(1024),
        "text_file": b"Invoice 42, total 1000 rupees. Please pay.",
        "empty": b"",
    }


SAMPLES = Path(__file__).resolve().parents[2] / "data" / "sample_invoices"


def sample(name: str) -> bytes:
    path = SAMPLES / name
    if not path.exists():
        pytest.skip(f"sample {name} missing — run scripts/generate_invoices.py")
    return path.read_bytes()


def manifest() -> dict[str, dict]:
    import json

    return {m["file"]: m for m in json.loads((SAMPLES / "manifest.json").read_text())["files"]}
