# AP Nexus — Intelligent Invoice Processing

Invoice in (PDF / scan / image) → explainable decision out: **APPROVED**, **PENDING** or **REJECTED**, orchestrated as
**LangGraph** state graphs by default, with every stage visible, every check stored as evidence, and a full audit trail.
The Render Free profile uses a sequential runner with the same stage logic to reduce first-job memory use.

> Case study: Zamp AI Solutions Analyst, PS-1 (Finance / AP). All data is synthetic.

## Documentation
| Doc | Contents |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Principles, architecture, module responsibilities, stack trade-offs, directory layout, milestones, **assumptions** |
| [docs/workflow.md](docs/workflow.md) | Pipeline diagram, decision rules, edge-case flowchart, demo scenario catalogue |
| [docs/database_schema.md](docs/database_schema.md) | ER diagram, tables, integrity rules |
| [docs/api_documentation.md](docs/api_documentation.md) | REST API (implemented ✅ / planned 🔜) |
| [docs/test_report.md](docs/test_report.md) | Every test layer with measured results, bugs found and fixed |
| [docs/evaluation.md](docs/evaluation.md) | Measured decision and extraction accuracy on the demo set (offline and LLM runs) |
| [docs/deployment.md](docs/deployment.md) | Docker, configuration, security for a shared link, database notes, operations |
| [docs/erp_integration.md](docs/erp_integration.md) | ERP connector design, SAP product-specific API/auth prerequisites, mapping, and go-live checklist |

## Run with Docker
```bash
docker compose up --build        # → http://localhost:8000  (LLM keys optional, read from backend/.env)
```
One container (API + workers + dashboard); data persists in the `apn-storage` volume. See
[docs/deployment.md](docs/deployment.md) — including what to change before sharing a link. The Dockerfile was not built
on the development machine (no Docker there); its runtime was verified on Linux / Python 3.12 instead (details there).

## Deploy on Render (free demo)
[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/yashasvi0904/AP-nexus)

Uses the root [`render.yaml`](render.yaml) Blueprint: one Docker web service, offline LLM parser, Tesseract OCR,
password gate (`APN_DEMO_PASSWORD`, asked for at creation). Data is lost on every restart or redeploy. See the
"Render Free demo" section of [docs/deployment.md](docs/deployment.md).

## Quick start (Windows / macOS / Linux)

```bash
cd backend
py -3.12 -m venv .venv            # macOS/Linux: python3.12 -m venv .venv
.venv/Scripts/activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env              # optional; defaults work offline

python -m app.cli init-db         # run migrations + load synthetic master data
uvicorn app.main:app --reload     # http://localhost:8000/docs
pytest                            # run the test suite
python -m app.cli reset-demo      # wipe uploads/decisions and re-seed (dev only)

# dashboard (React + Vite + TypeScript + Tailwind) — Node 20+
cd ../frontend
npm install
npm run dev                       # http://localhost:5173 (proxies /api to :8000)
npm run build                     # → frontend/dist, then served by FastAPI at http://localhost:8000
npm test                          # frontend unit tests (Vitest)
cd ../backend

# demo inputs (22 files incl. scans, unreadable, invalid) + an accuracy run
cd .. && backend/.venv/Scripts/python scripts/generate_invoices.py
backend/.venv/Scripts/python scripts/run_samples.py            # offline
backend/.venv/Scripts/python scripts/run_samples.py --llm -v   # with configured LLMs
backend/.venv/Scripts/python scripts/evaluate.py [--llm]         # measured accuracy → docs/evaluation.md
```

### Demo: EC-4 split billing (cumulative overbilling)
With the server running (`uvicorn app.main:app`):
```bash
backend/.venv/Scripts/python scripts/demo_ec4.py --reset
```
It wipes demo data, processes invoices 1 (₹40,000) and 2 (₹35,000) of PO-2026-0501 as history through the real
pipeline, uploads invoice 3 (₹40,000) and prints the result: "Over PO by ₹15,000.00", nothing reserved. Use `--reset`
for every rehearsal — re-uploading invoice 3 without it is (correctly) caught as a duplicate. History alone:
`python -m app.cli seed-demo-history` (idempotent; records are marked `source=demo`).

LLMs are optional. Put keys in `backend/.env` (never `.env.example`): `APN_LLM_PROVIDER=groq`,
`APN_GROQ_API_KEY`, `APN_GROQ_MODEL=openai/gpt-oss-120b`, `APN_LLM_FALLBACKS=gemini`, `APN_GEMINI_API_KEY`.
Without keys the offline rule parser is used.

Dev auth: send `X-User-Token` (tokens in `data/master/users.json`, e.g. `dev-clerk-token`).
With `APN_REQUIRE_AUTH=false` (default in dev) unauthenticated requests act as admin. In the dashboard, the
avatar menu switches between the seeded personas (admin, AP clerk, two reviewers with different approval limits,
read-only auditor); the server enforces every permission — the UI only hides what a role cannot do.

### The dashboard
| Page | What it shows |
|---|---|
| Dashboard | Live counts and values by status, payment holds, extraction success, processing time, duplicates, top findings, stage outcomes per invoice, vendors by exceptions, recent runs |
| Upload & process | Drag-and-drop (one file → live view; several → bulk, each tracked); the demo invoice set runnable in one click |
| Live run view | Every stage as it executes (replayed at a readable pace when it finishes faster), per-invoice progress for multi-invoice PDFs, live audit log, decision with evidence |
| Invoice queue / detail | Server-side filters + search; original PDF beside the extracted fields (confidence, source evidence), decision & evidence, checks, PO/GRN match, duplicates & memory, reviews & vendor emails, audit trail, pipeline |
| PO / GRN matching | Three-way match per invoice, cumulative PO utilisation, over-billing, allocations |
| Review center | Tasks by numeric priority with reasons, next steps and suggested reviewer; approve (sends `expected_codes`) / reject / request info / correct fields / clear duplicate / save price resolution |
| Payment queue | Approved invoices by due date; **payment holds** when a memory record behind an approval is revoked (released only by a reviewer whose limit covers the amount, with a recorded reason) |
| Vendor emails | Drafts, stale drafts (edited by a person, then findings changed), approved, discarded |
| Exception memory | Records in force / expired / revoked, guardrails, usage ledger, revoke |
| Audit & reports | Full audit trail with filters; CSV exports (invoice register, payment hand-off, audit) |
| Settings | Versioned business rules (admin edits with reason), vendor master, ERP integration design/status (not live), admin-only vendor/PO/GRN CSV import, extraction engine status, demo reset |

#### Loading your own master data

Administrators can use **Settings → Master-data import** to import UTF-8 CSV files for vendors, purchase orders (one row per PO line), and goods receipts (one row per received PO line). Header-only templates are available in the UI. Files are limited to 5 MB and 10,000 rows each; a submission is atomic, rejects duplicate master keys, and adds an audit event. Vendors and POs may also be created from the invoice detail page when an invoice has no matched vendor. Those extracted values are unverified and must be checked before saving.

Creating a vendor or PO does not create a goods receipt, approve an invoice, or authorize payment. Import the actual receipt quantities separately, then use **Re-process** on affected invoices so the normal validation and three-way match rerun against the new data. GSTIN checks are structural only and do not verify a registration with GSTN.

## Status

| Phase | State |
|---|---|
| 1 Foundation: schema, migrations, config, ingestion API, synthetic data | ✅ done |
| 2 Document intelligence: quality, OCR ladder, LLM + rule extraction, grounding, confidence, live job events | ✅ done |
| 3 Compliance: vendor verification, GSTIN + simulated registry, GST/HSN rules, arithmetic, duplicates | ✅ done |
| 4 Reconciliation: PO identification, line + bundle + split-line matching, line discounts, price tolerance, race-safe cumulative PO allocation, GRN 3-way match | ✅ done — 206 tests passing, see [docs/test_report.md](docs/test_report.md) |
| 5 Exception memory: guarded reuse of past human resolutions (EC-6), reviewer feedback → scoped records, revoke, usage trail | ✅ done — 223 tests passing |
| 6 Decision engine & human review: APPROVED / PENDING / REJECTED with grounded explanations, review tasks, approve / reject / request info / correct fields, vendor drafts, payment queue, dashboard metrics | ✅ done — 278 tests passing (incl. Phase 6 race / fail-closed hardening) |
| 7 Dashboard: live run view, upload center, invoice queue & intelligence view, PO/GRN matching, review center, exception memory, payments, vendor emails, audit & reports, settings | ✅ done — 297 backend tests, 25 frontend unit tests, 61 browser checks — see [docs/test_report.md](docs/test_report.md) |
| 8 Evaluation & deployment: measured accuracy, database integrity, security, concurrent submissions (real workers), Dockerfile + compose, Linux runtime verification | ✅ done — 326 backend tests (also on Linux / Python 3.12), 25 frontend unit tests, 60 browser checks; pipeline on LangGraph; Docker image not built locally (see deployment.md) |

## Known limitations
* **Synthetic data.** The tax rates are illustrative, the GST registry is simulated, and the vendors, POs and GRNs are made up.
* **No payments or email.** Nothing is paid; vendor emails stop at "approved — ready to send".
* **One instance on SQLite.** PostgreSQL is designed for but untested; scaling out needs an external job queue.
* **LLM extraction varies between runs** on noisy scans. A low-confidence critical field always routes to review, never to approval (see docs/evaluation.md).
* **Exception memory** resolves price variances only; its validity is judged on the invoice date.
* **Re-deciding** applies the rules to stored evidence; checks re-run only through field correction or re-processing.
* **An unreadable invoice** cannot be corrected field by field; a legible copy must be uploaded.
* **The 'low' review priority** is never assigned by the rules (tasks are high or medium).
* **Not tested in the browser:** a live interruption *inside* an invoice-level stage (those stages take milliseconds), and a physical network loss (emulated instead).
