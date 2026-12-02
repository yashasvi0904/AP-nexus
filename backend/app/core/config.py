"""Infrastructure settings loaded from environment variables / .env.

Business rules (tolerances, thresholds, approval limits) are NOT here — they live in the
versioned `system_configurations` table so they can be changed from the Settings page with
an audit trail. This module only holds deployment concerns: paths, secrets, limits.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="APN_",
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: str = Field("dev", description="dev | test | prod")
    log_level: str = "INFO"
    log_json: bool = True

    database_url: str = f"sqlite:///{(REPO_ROOT / 'storage' / 'ap_nexus.db').as_posix()}"
    storage_dir: Path = REPO_ROOT / "storage"
    data_dir: Path = REPO_ROOT / "data"

    # Upload hard limits (infrastructure guard rails; business limits live in DB config)
    max_upload_mb: int = 15
    max_pdf_pages: int = 50
    max_bulk_files: int = 25
    max_image_pixels: int = 60_000_000

    # Processing
    worker_threads: int = 2
    process_inline: bool = False  # tests: run the pipeline synchronously inside the request
    warm_up_ocr: bool = True
    ocr_engine: Literal["rapidocr", "tesseract"] = "rapidocr"
    workflow_engine: Literal["langgraph", "inline"] = "langgraph"

    # LLM (optional — the pipeline runs fully offline without a key)
    # Primary provider; on error/timeout the client falls back through llm_fallbacks, then offline.
    llm_provider: str = Field("offline", description="offline | groq | gemini | openai")
    llm_fallbacks: str = Field("gemini", description="comma-separated fallback providers")
    groq_api_key: str | None = None
    groq_model: str | None = None  # chosen from the key's model list at setup
    # Optional second Groq model (separate per-model rate bucket). Off by default: in testing
    # gpt-oss-20b twice reported a PIN code as an invoice number; gpt-oss-120b and Gemini did not.
    groq_secondary_model: str | None = None
    llm_cache_enabled: bool = True
    llm_max_wait_s: float = 12.0  # max time to wait for a token budget to reset before moving to the next provider
    gemini_api_key: str | None = None
    # 3.5-flash-lite: ~1s latency in testing; 3.7/3.8-flash were returning 503 (overloaded).
    gemini_model: str = "gemini-3.5-flash-lite"
    openai_api_key: str | None = None
    openai_model: str = "gpt-4o-mini"
    llm_timeout_s: int = 45

    # Auth: when false (local dev only) requests without a token act as the seeded admin.
    require_auth: bool = False
    # Shared access password for a demo deployment (gate in front of the whole site; unset = no gate)
    demo_password: str | None = None

    @property
    def documents_dir(self) -> Path:
        return self.storage_dir / "documents"

    @property
    def quarantine_dir(self) -> Path:
        return self.storage_dir / "quarantine"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    def ensure_dirs(self) -> None:
        for d in (self.storage_dir, self.documents_dir, self.quarantine_dir):
            d.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
