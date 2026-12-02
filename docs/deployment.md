# AP Nexus — Deployment & installation

## What ships
One container image: the FastAPI API, the pipeline workers (in-process thread pool), and the built React dashboard,
served from the same origin. Runtime state lives under `/app/storage`: the SQLite database, stored originals,
quarantined uploads and the LLM response cache. Mount a volume there.

```bash
docker compose up --build            # → http://localhost:8000
# or
docker build -t ap-nexus .
docker run -p 8000:8000 -v apn-storage:/app/storage --env-file backend/.env ap-nexus
```

The image build also runs the frontend unit tests (`npm test`) before `npm run build`. On first start the
container runs the database migrations and seeds the synthetic master data. Startup is idempotent.

### Verification status (be precise about this)
| Item | Status |
|---|---|
| `Dockerfile` / `docker-compose.yml` | Written, but **not built on this machine**: Docker is not installed here and could not be installed without administrator rights. |
| Container runtime equivalent | **Verified.** On Linux (Ubuntu 26.04 under WSL2) with Python 3.12.16 and exactly `backend/requirements.txt`, the full backend suite passed (326 tests, including LangGraph). The server started from an empty database (6 migrations, seed), served the built dashboard and client-side routes, and processed 7 scenarios correctly, including OCR of scanned invoices. |
| Frontend build stage | **Verified on Linux** with Node 22: `npm ci`, `npm test` (25 passed), `npm run build` from a clean copy, exactly as the Dockerfile runs them. |
| First `docker build` | Still to be run on a machine with Docker (or by the host). Expected risk: the system libraries for OpenCV/ONNX Runtime (`libgl1`, `libglib2.0-0`, `libgomp1` are installed in the image). |

## Configuration (environment variables, prefix `APN_`)
| Variable | Default | Notes |
|---|---|---|
| `APN_ENVIRONMENT` | `dev` | `dev` enables the demo conveniences: persona switcher with dev tokens, demo samples, demo reset, EC-4 history seeding. **`prod` disables all of them.** |
| `APN_REQUIRE_AUTH` | `false` | `false`: requests without a token act as the admin (dev only). **Set `true` anywhere other people can reach.** |
| `APN_LLM_PROVIDER` / `APN_LLM_FALLBACKS` | `offline` / `gemini` | `groq`, `gemini`, `openai` or `offline`. Without keys the offline rule parser is used. |
| `APN_GROQ_API_KEY`, `APN_GROQ_MODEL`, `APN_GEMINI_API_KEY` | — | Secrets. Pass via `--env-file` or the host's secret store. Never baked into the image (`.dockerignore` excludes every `.env`). |
| `APN_DATABASE_URL` | SQLite in `/app/storage` | See "Database" below. |
| `APN_WORKER_THREADS` | `2` | Pipeline workers per process. |
| `APN_MAX_UPLOAD_MB`, `APN_MAX_BULK_FILES` | 15, 25 | Upload limits (per file, per bulk upload). |
| `APN_OCR_ENGINE` | `rapidocr` | `tesseract` selects the lower-memory OCR path used by Render. |
| `APN_WORKFLOW_ENGINE` | `langgraph` | `inline` runs the same stage logic sequentially without loading LangGraph; Render uses this profile. |
| `APN_MAX_IMAGE_PIXELS` | 60,000,000 | Maximum decoded image size; Render sets this to 12,000,000. |

### Exposing it to other people (e.g. a demo link)
* `dev` + `REQUIRE_AUTH=false` means **anyone with the URL is an administrator** and can read the dev tokens.
  Use it only behind access control: a private tunnel, the host's password protection, or an IP allow-list.
* For an open link use `APN_ENVIRONMENT=prod` and `APN_REQUIRE_AUTH=true`, and issue per-user tokens privately.
  The dashboard then shows a sign-in screen. The demo sample buttons are disabled in `prod`, so upload the sample
  files from `data/sample_invoices/` instead.
* LLM keys on a public deployment spend your provider quota on every upload. Rate limits are handled (cooldown,
  fallback, offline parser), but cost is not capped.

### Render Free demo

The root `render.yaml` defines a password-gated, offline-only demo service. It uses Tesseract instead of RapidOCR's
ONNX Runtime model and the inline stage runner instead of loading LangGraph on the first job, reducing memory spikes
on the 512 MB instance. Both workflow engines use the same stage functions and decision rules. The Docker image
installs Tesseract. In Render, create a Blueprint from the repository and enter a value for `APN_DEMO_PASSWORD`
when prompted. Keep the current changes in the selected Git branch before deploying.

This is for a short demo, not production: the free service has 512 MB RAM, sleeps after 15 minutes without traffic,
and its local filesystem is erased when it sleeps, restarts, or redeploys. The SQLite database, uploaded invoices,
and imported master data can therefore be lost; re-import custom data after a restart. OCR processes one page at a
time without model warm-up, upscaling, or denoising, and images are limited to 12 megapixels. Tesseract accuracy in
this deployment profile has not been measured. Docker and the Tesseract binary are unavailable on the development
machine, so the container build and live Render memory use still need verification after deployment. Uncertain scans
should go to review. Do not upload confidential invoices.

## Database
* **SQLite (shipped, tested).** WAL mode. Every transaction that writes starts with `BEGIN IMMEDIATE`: it takes the
  write lock first and waits up to 30 s for it, so concurrent workers and requests queue instead of failing. Code
  never holds the lock across OCR or LLM calls. Read-only requests (dashboard, live stream) use deferred
  transactions and never block the pipeline. Verified by tests with real background workers: 8 concurrent uploads,
  and 3 invoices racing for one PO (never over-allocated).
* **Single instance only.** Jobs run on an in-process worker pool. Running two containers on one SQLite file is not
  supported.
* **PostgreSQL: designed for, not yet tested.** The allocation and memory paths lock rows with `SELECT … FOR UPDATE`
  on PostgreSQL. Point `APN_DATABASE_URL` at PostgreSQL only after running the test suite against it. Scaling out
  also needs an external job queue in place of the in-process pool.

## Without Docker (reproducible local install)
See the README "Quick start". In short: Python 3.12 venv, then `pip install -r backend/requirements.txt`, then
`python -m app.cli init-db`; for the UI, `npm ci && npm run build` in `frontend/`; then
`uvicorn app.main:app` from `backend/`.

## Operations
* Health: `GET /api/health` (the image has a Docker `HEALTHCHECK`).
* Logs: JSON lines on stdout (`APN_LOG_JSON=true`), with secrets redacted.
* Restarts are safe. Interrupted runs are marked failed and can be re-processed from the run view; queued runs
  resume; invoices left mid-pipeline become PENDING / PROCESSING_ERROR, with PO reservations and memory uses released
  and a review task opened.
* Backups: copy `/app/storage` (database plus originals) while the container is stopped, or use SQLite's
  `.backup` command.
