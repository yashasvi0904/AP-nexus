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
| `APN_MAX_IMAGE_PIXELS` | 60,000,000 | Maximum decoded image size; Render sets this to 8,000,000. |
| `APN_MAX_PDF_PAGES` | 50 | Maximum pages per PDF; Render sets this to 10. |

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
installs Tesseract.

Steps:
1. Commit and push to `main` on GitHub. Render builds from the repository, not from local files.
2. In the Render dashboard: **New → Blueprint**, connect the GitHub repository, and select it. Render reads
   `render.yaml` (Docker runtime, Free plan, Singapore region, `main` branch).
3. When prompted, enter a value for `APN_DEMO_PASSWORD`. This is the access password visitors must type.
4. Click **Apply**. The first build takes several minutes: it runs the frontend tests and build, then installs
   the Python dependencies. The service is live when `/api/health` responds, at `https://ap-nexus-demo.onrender.com`
   (or with a suffix if that name is taken).
5. Later pushes to `main` redeploy automatically (`autoDeploy: true`).

The container listens on Render's `$PORT` (the Blueprint sets it to 8000) and trusts the proxy's forwarded
headers, so the gate cookie is marked `Secure` over HTTPS. `/api/health` is exempt from the password gate so
Render's health check passes.

#### Memory on the 512 MB instance (measured)
Measured on Linux (Python 3.12, Tesseract 5.5) with exactly the `render.yaml` environment. "Peak" is the server
process plus its Tesseract child, sampled every 50 ms; "after" is the server once the work finished.

| Scenario | Peak | After |
|---|---|---|
| Idle after startup | 153 MB | — |
| All 22 demo samples submitted at once, 3 rounds in a row | 316 / 315 / 316 MB | 229 / 232 / 234 MB |
| Bulk upload of all 22 samples in one request | 318 MB | 236 MB |
| 7.9 MP photo (largest accepted) | 436 MB | 230 MB |
| 10-page scanned PDF (largest accepted) | 283 MB | 228 MB |
| 12 MP photo / 11-page PDF | rejected at upload (`IMAGE_TOO_LARGE` / `FILE_TOO_MANY_PAGES`) | — |

Before the fixes below, clicking all demo samples quickly peaked at 518 MB, and memory grew by about 35 MB per scanned
page processed and was never released (547 MB after one 50-page scan). The fixes:
* MuPDF's process-wide cache of decoded page images is emptied after every page render and after every job
  (`app/core/memory.py`). This was the cause of the growth; Python and NumPy memory itself stayed flat.
* After each job, freed memory is returned to the OS (`gc` + glibc `malloc_trim`).
* Uploads are validated one at a time (validation fully decodes images).
* `MALLOC_ARENA_MAX=2` and single-threaded Tesseract/OpenMP/OpenBLAS (`render.yaml`).
* Lower limits on Render: 8 megapixels per image, 10 pages per PDF.

Not measured: memory as Render's container accounting reports it (it may include more than process RSS), and speed.
Render Free has about 0.1 CPU. A scanned page took 2–3 s locally on a full CPU, and the worst demo scan 21 s, so expect
up to several minutes per scanned file on Render. Text PDFs take under a second locally.

#### Limits of the demo
This is for a short demo, not production: the free service sleeps after 15 minutes without traffic, and its local
filesystem is erased when it sleeps, restarts, or redeploys. The SQLite database, uploaded invoices, and imported
master data can therefore be lost; re-import custom data after a restart. OCR runs without model warm-up, upscaling,
or denoising. With Tesseract, 20 of the 22 demo samples reach their expected outcome; the two that differ are scans:
`H2_nilgiri_scanned.pdf` goes to PENDING (missing fields) instead of APPROVED, and `EC3a_sahyadri_resent_scan.jpg` to
PENDING (low confidence) instead of REJECTED as a duplicate. The default RapidOCR profile handles both but peaks at
about 940 MB. The Docker image itself has not been built on the development machine; the first Render build is its
first build. Do not upload confidential invoices.

### Railway (30-day trial)

Railway builds the same Dockerfile and runs the same low-memory profile as Render. Unlike Render Free, a Railway
volume keeps the database and uploaded invoices across restarts and sleep. Trial: 30 days, a one-time $5 of usage,
1 GB RAM, 0.5 GB volume. When the 30 days end or the $5 is spent, the service stops. No `railway.json` is used:
Railway's config-as-code file is deprecated, and the dashboard settings below are all that is needed.

1. Push to `main` on GitHub. At railway.com, sign in with GitHub, then **New Project → Deploy from GitHub repo**,
   and pick the repository. Railway finds the `Dockerfile` and builds it (several minutes; the build also runs the
   frontend tests).
2. Service → **Variables → Raw Editor**, paste this, and replace the password with a long random one:
   ```
   PORT=8000
   APN_DEMO_PASSWORD=change-me-to-a-long-random-password
   APN_ENVIRONMENT=dev
   APN_REQUIRE_AUTH=false
   APN_LOG_JSON=true
   APN_LLM_PROVIDER=offline
   APN_LLM_FALLBACKS=offline
   APN_OCR_ENGINE=tesseract
   APN_WORKFLOW_ENGINE=inline
   APN_WARM_UP_OCR=false
   APN_WORKER_THREADS=1
   APN_MAX_IMAGE_PIXELS=8000000
   APN_MAX_PDF_PAGES=10
   MALLOC_ARENA_MAX=2
   OMP_THREAD_LIMIT=1
   OMP_NUM_THREADS=1
   OPENBLAS_NUM_THREADS=1
   RAILWAY_RUN_UID=0
   ```
   `RAILWAY_RUN_UID=0` is required with a volume: Railway mounts volumes as root, and the image otherwise runs as
   uid 1000, which could not write the database.
3. Add a volume: right-click the project canvas (or ⌘K / Ctrl+K) → **Volume**, attach it to the service, and set the
   mount path to **`/app/storage`**. The SQLite database, stored originals and quarantine live there.
4. Service → **Settings → Networking → Generate Domain**, target port **8000**.
5. Optional: **Settings → Deploy → Healthcheck Path** `/api/health` (Railway checks it only while deploying).
6. Recommended: **Settings → Serverless** on. The service then sleeps 5–10 minutes after its last outbound traffic
   and wakes on the next request (the first request can be slow or return 502; reload). This saves trial credit. It
   takes effect on the next deploy. An open run page keeps the service awake while it streams.

The memory figures above apply unchanged (the trial allows 1 GB, so there is headroom). If the stored data outgrows
the 0.5 GB volume, uploads fail; use **Settings → Reset demo data** (deletes stored invoices and re-seeds master data).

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
