# AP Nexus — one container: FastAPI API + pipeline workers + the built dashboard (same origin).
#   docker build -t ap-nexus .
#   docker run -p 8000:8000 -v apn-storage:/app/storage --env-file backend/.env ap-nexus
# Runtime data (SQLite database, stored originals, LLM cache) lives in /app/storage — mount a volume.

# ---------- 1. build the dashboard -------------------------------------------------------------
FROM node:22-slim AS ui
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm test && npm run build

# ---------- 2. runtime ---------------------------------------------------------------------------
FROM python:3.12-slim AS app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
# OpenCV / ONNX Runtime shared libraries (RapidOCR pulls in the full opencv wheel)
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 tesseract-ocr \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt
COPY backend/ backend/
COPY data/ data/
COPY --from=ui /src/frontend/dist frontend/dist

# non-root user (uid 1000: the uid Hugging Face Spaces and most hosts run containers as); only storage is writable
RUN useradd --create-home --uid 1000 apn \
 && mkdir -p /app/storage \
 && chown -R apn:apn /app/storage
USER apn
ENV HOME=/home/apn

WORKDIR /app/backend
ENV APN_ENVIRONMENT=dev \
    APN_LOG_JSON=true
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"
# One process: jobs run on an in-process worker pool and SQLite has a single writer — scale out only with
# PostgreSQL and an external queue (see docs/deployment.md).
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
