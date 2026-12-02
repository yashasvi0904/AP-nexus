"""FastAPI application factory."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import core, documents, master_data, memory, processing, review, ui
from app.core.config import get_settings
from app.core.gate import install_gate
from app.core.logging import configure_logging
from app.db.session import init_engine

log = logging.getLogger("apnexus")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if settings.environment != "test":
        from app.cli import init_db  # migrations + idempotent seed

        init_db()
        from app.workflow.runner import recover_jobs

        log.info("job recovery", extra={"data": recover_jobs()})
        if settings.warm_up_ocr and settings.ocr_engine == "rapidocr":
            import threading

            from app.services.ocr import warm_up

            threading.Thread(target=warm_up, name="ocr-warmup", daemon=True).start()
    log.info("AP Nexus started", extra={"data": {"env": settings.environment, "llm": settings.llm_provider}})
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    settings.ensure_dirs()
    init_engine(settings.database_url)

    app = FastAPI(
        title="AP Nexus",
        description="Intelligent invoice processing: invoice in → explainable decision out.",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],  # Vite dev server
        allow_methods=["*"],
        allow_headers=["*"],
    )
    install_gate(app)  # no-op unless APN_DEMO_PASSWORD is set
    app.include_router(memory.router, prefix="/api")  # before core: /exceptions/policy must win over /exceptions/{id}
    app.include_router(core.router, prefix="/api")
    app.include_router(master_data.router, prefix="/api")
    app.include_router(documents.router, prefix="/api")
    app.include_router(processing.router, prefix="/api")
    app.include_router(review.router, prefix="/api")
    app.include_router(ui.router, prefix="/api")
    _mount_frontend(app)
    return app


def _mount_frontend(app: FastAPI) -> None:
    """Serve the built dashboard (frontend/dist) from the same origin — one container, one URL.
    Unknown non-API paths return index.html so client-side routes (/invoices/12) work on reload."""
    from pathlib import Path

    from fastapi import HTTPException
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if not (dist / "index.html").exists():
        return  # dev: the Vite server (port 5173) serves the UI and proxies /api
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/") or path in ("docs", "openapi.json", "redoc"):
            raise HTTPException(404, "Not found")
        f = (dist / path).resolve()
        if path and f.is_file() and f.is_relative_to(dist):
            return FileResponse(f)
        return FileResponse(dist / "index.html")


app = create_app()
