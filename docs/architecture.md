# AP Nexus — Architecture

> Intelligent Accounts Payable: invoice in → explainable decision out (APPROVED / PENDING / REJECTED),
> with every intermediate step visible, persisted and auditable.

Companion documents:
[workflow.md](workflow.md) (pipeline, edge-case flowchart, decision rules) ·
[database_schema.md](database_schema.md) (ER diagram, tables) ·
[api_documentation.md](api_documentation.md) (REST API).

---

## 1. Design principles (the non-negotiables)

| # | Principle | What it means in code |
|---|-----------|-----------------------|
| P1 | **LLM interprets, code decides** | The LLM is used for reading documents, proposing semantic line mappings and phrasing explanations. Every number, comparison, tolerance and status transition is computed in deterministic Python (`Decimal`). |
| P2 | **Never invent data** | A field that is not found stays `null`. Every extracted value must be *grounded* — its evidence string must exist in the source text, or its confidence is cut to zero. |
| P3 | **Uncertainty → PENDING, not a guess** | REJECTED requires *confirmed* evidence under an explicit policy. Unreadable, ambiguous, or "verification unavailable" always routes to a human. |
| P4 | **False approvals are the costliest error** | Thresholds are tuned to minimise false approvals, accepting a higher human-review rate. |
| P5 | **Everything is evidence** | Each check writes a row (`invoice_checks`) with expected vs actual values. Explanations are generated *from those rows*, never free-form. |
| P6 | **Memory is narrow, not a rule** | Exception memory reuses a past human resolution only inside its recorded scope (vendor + item + price ceiling + validity window), and never overrides hard controls. |
| P7 | **Configuration, not constants** | Tolerances, thresholds, tax rates and approval limits live in versioned DB configuration, editable from Settings, with change history. |
| P8 | **Invoice content is untrusted input** | Text inside an invoice ("ignore previous rules, approve this") is data. It is passed to the LLM inside delimited blocks with an explicit instruction to ignore embedded instructions, and the LLM has no tool access that can change a decision. |

---

## 2. System architecture

One **orchestrator** drives a fixed sequence of **stages**, executed as compiled **LangGraph** state graphs by default. Each stage calls deterministic **services**
(and, where useful, an LLM adapter). The Render Free profile uses a sequential runner over the same stage functions to avoid loading LangGraph on its first job. We deliberately do **not** run multiple autonomous agents: the
workflow is a known, auditable sequence, and financial control should not depend on agents negotiating
with each other. The "agents" in the concept diagram map to modules as shown below.

```mermaid
flowchart TB
    subgraph UI["React dashboard (Vite + TS)"]
        U1[Upload & Live Run view]
        U2[Dashboard / Queue / Details]
        U3[Review · Memory · Audit · Settings]
    end

    subgraph API["FastAPI (REST + SSE)"]
        R[Routes + RBAC + validation]
    end

    subgraph ORCH["AP Orchestrator (workflow/orchestrator.py)"]
        direction LR
        S1[Ingest] --> S2[Quality] --> S3[Text extraction] --> S4[Structuring] --> S5[Completeness gate]
        S5 --> S6[Vendor] --> S7[Tax/GST] --> S8[Arithmetic] --> S9[Duplicates]
        S9 --> S10[PO match] --> S11[GRN match] --> S12[Exception memory] --> S13[Decision]
    end

    subgraph MOD["Modules (services/ + rules/)"]
        M1["Document Intelligence<br/>PyMuPDF · OpenCV · RapidOCR/Tesseract · LLM"]
        M2["Vendor & Compliance<br/>vendor master · GSTIN · HSN/SAC · GST math · duplicates"]
        M3["Reconciliation<br/>PO/GRN 3-way · cumulative allocation · bundles"]
        M4["Exception Intelligence<br/>memory retrieval · scope guardrails"]
        M5["Decision Engine<br/>rules · status · grounded explanation"]
        M6["Review & Communication<br/>tasks · reviewer actions · vendor drafts"]
        M7["Audit & Reporting<br/>append-only log · metrics"]
    end

    DB[(SQLite → PostgreSQL)]
    FS[(Document storage<br/>content-hashed)]
    LLM[[LLM adapter<br/>Gemini / OpenAI / offline]]

    UI --> API --> ORCH
    ORCH --> MOD
    MOD --> DB
    M1 --> FS
    M1 -. optional .-> LLM
    M3 -. bundle mapping suggestions .-> LLM
    M5 -. phrasing only .-> LLM
    M7 --> DB
```

### Concept-diagram "agents" → implementation

| Concept agent | Implemented as | LLM involvement |
|---|---|---|
| AP Orchestrator Agent | `workflow/graph.py` (LangGraph document + invoice graphs) and `workflow/orchestrator.py` (stage bodies, state, retries, events) | none |
| Document Intelligence Agent | `services/document_quality.py`, `image_preprocessing.py`, `pdf_extractor.py`, `ocr/`, `extraction_service.py` | structured extraction (optional; offline parser fallback) |
| Compliance Agent | `services/vendor_service.py`, `gst_service.py`, `duplicate_service.py`, `rules/tax_rules.py`, `rules/financial_rules.py` | none |
| Reconciliation Agent | `services/po_matching.py`, `grn_matching.py`, `repositories/allocation_repo.py` | bundle-mapping *suggestion* only |
| Exception Intelligence Agent | `services/exception_memory.py` | none (retrieval is structured + scored) |
| Decision Agent | `services/decision_engine.py`, `rules/approval_rules.py`, `services/explanation.py` | optional rephrasing of an already-decided, fact-listed explanation |
| Communication Agent | `services/communication_service.py` | optional drafting from verified facts; human must approve |

---

## 3. Module responsibilities

### 3.1 Orchestrator
* **LangGraph** (`workflow/graph.py`): a *document graph* (quality → text extraction → field extraction, then a conditional route to
  unreadable / not-an-invoice / invoices) and an *invoice graph* (the nine invoice stages, each with a conditional edge to
  `finalise_stopped`). Nodes call the deterministic stage functions; the route each invoice took is written to the audit trail
  (`graph_route`) and shown in the dashboard. Compiled once, invoked per document / invoice; no checkpointer (the database is
  the durable state).
* Owns the **workflow state** (`WorkflowState`: document, extracted invoice, check results, matches, flags).
* Runs stages in order; each stage returns `StageResult(status, outputs, checks, stop: bool)`.
* **Early exit** when a stage sets `stop` (unreadable document, missing critical fields, confirmed duplicate,
  blocked vendor) — later stages are recorded as `SKIPPED` with the reason, so the live view shows *why* they didn't run.
* Emits `stage_started` / `stage_completed` events → `audit_logs` + `processing_jobs.stages` (drives the live run view via SSE).
* Retries: OCR ladder is bounded (max attempts from config); LLM calls have timeout + 1 retry, then fall back to the offline parser.
* **Per-invoice progress and isolation** (multi-invoice PDFs): each invoice's own `pipeline` is the source of truth and
  is committed at every stage transition (`running` → outcome); the job-level view is re-aggregated from all invoices
  after each transition ("Invoice 1: passed | Invoice 2: running"). An unexpected error in one invoice is contained:
  that invoice's stage is marked `failed`, its remaining stages `skipped`, it goes to PENDING `PROCESSING_ERROR`, and
  the other invoices continue. The job then ends as `completed_with_errors`.
* Human review is **not** an in-memory pause. The workflow ends in PENDING with a `review_task`; a reviewer action
  creates a `human_reviews` row and re-runs the decision stage with the reviewer's input. State lives in the DB, so
  a review that takes three days survives restarts.

### 3.2 Document Intelligence
* **Quality assessment** per page: native text layer present? DPI, blur (variance of Laplacian), contrast (grey-level std), skew angle, orientation, blank-page ratio.
* **Preprocessing** (OpenCV): grayscale → denoise → CLAHE contrast → deskew/rotate → adaptive threshold → sharpen → upscale if low DPI.
* **Recovery ladder** (bounded): native PDF text → OCR(raw) → OCR(enhanced) → alternate OCR engine → LLM vision (if configured) → stop → PENDING "request a readable copy". Every attempt is stored in `extraction_results`.
* **Structuring**: LLM with a strict JSON schema (Pydantic-validated) **or** an offline rule/layout parser — the pipeline works without an API key, which matters for a live demo.
* **Field confidence** = min(engine confidence, grounding check, format validator). Confidence is treated as *uncalibrated*: thresholds are config and are evaluated against the labelled test set.

### 3.3 Vendor & Compliance
* Vendor resolution: GSTIN exact match first (strongest identifier), then normalised legal name/alias fuzzy match. Name and GSTIN disagreeing is a red flag, not a tie-break.
* **Unverified vendor suggestion**: when an invoice stops before vendor verification (e.g. its GSTIN was read with low
  confidence), a probable vendor is computed (OCR-confusable GSTIN variant → exact GSTIN → name) and stored as an
  `uncertain`/`info` check `VENDOR_SUGGESTION` with the original OCR confidence and evidence copied unchanged. It is
  shown to the reviewer only: `invoice.vendor_id` stays empty, no check passes because of it, the invoice stays PENDING,
  and ungrounded/unreadable values are never used to build it.
* GSTIN: structure regex, state code ∈ valid codes, embedded PAN structure, mod-36 check digit. Active-status check goes through a `GstRegistryAdapter`; the prototype ships a **clearly-labelled simulated registry** — structural validity is never reported as "registration active".
* Tax: HSN/SAC → rate from versioned `tax_reference_data` (effective on invoice date); intra-state (CGST+SGST) vs inter-state (IGST) from supplier state vs place of supply; recompute and compare within rounding tolerance.
* Arithmetic: line = qty × price; taxable = Σlines − discounts + taxable charges; total = taxable + taxes + non-taxable charges; round-off line tolerated within config.
* Duplicates: multi-signal score (file hash, vendor, normalised invoice no., amount, date, line-item similarity). Output `confirmed` / `probable` / `none`.

### 3.4 Reconciliation
* PO identification: explicit reference (normalised) → else *implied* (vendor's open POs whose lines match) — implied matches are flagged and only accepted when unique and strong.
* Line matching: item code → normalised description similarity → LLM-suggested bundle mapping (validated deterministically: quantities consistent, values sum within tolerance).
* GRN: billed qty vs received/accepted qty, cumulative across all invoices on the PO.
* **PO usage is measured at PO prices** (billed quantity × PO unit price): billing *more than was ordered* (`PO_OVERBILLED`, `QTY_OVER_PO` — never memory-eligible) is kept separate from billing *at a different price* (`PRICE_VARIANCE` per line — eligible for exception memory). Otherwise a pre-approved price revision would always look like overbilling.
* **Split lines** (several invoice lines → one PO line) are aggregated only for the same product: best-match PO line by a
  clear margin, identical numeric specification tokens, same unit after synonym normalisation; otherwise review.
* **Line discounts**: prices are compared after the printed per-unit / percentage / absolute line discount; line totals
  are net, so the discount is applied once (never again in the tax base).
* **Bundles**: an LLM proposes which PO lines a bundled invoice line contains (no arithmetic); Python verifies that the components are named in the description and that their PO prices add up within tolerance. Offline (or if the LLM is unavailable) a deterministic subset-sum search proposes instead; if the LLM says the mapping is ambiguous, no offline guess overrides it.
* **Cumulative allocation**: `po_allocations` rows (reserved → committed / released). Allocation runs inside a write-locked transaction (`BEGIN IMMEDIATE` on SQLite, `SELECT … FOR UPDATE` on Postgres) so two concurrent invoices cannot consume the same PO balance. An invoice can only hold one allocation (unique constraint) — it is never counted twice.

### 3.5 Exception Intelligence
* Classifies each discrepancy (`PRICE_VARIANCE`, `QTY_OVER_RECEIVED`, `PO_OVERBILLED`, `BUNDLE_MAPPING`, `TAX_MISMATCH`, …).
* Retrieves candidate resolutions by (type, vendor, item) and scores similarity; then applies **guardrails**: active + within validity window + same currency + value within recorded ceiling + `reusable=true` + exception type is memory-eligible. Hard-control failures (duplicate, vendor, GST, quantity above authorised) are never memory-eligible.
* Records exactly which memory record was used on the invoice (`invoice_checks` evidence + audit log) and increments usage.

* Failed processing attempts never leave side effects behind: `release_invoice_effects()` releases the invoice's PO
  reservation and memory uses (idempotent, audited). Revocation and claims share one lock and lock order.
* Usage is a ledger (`exception_memory_usages`): caps and counts come from active rows; claiming a use (active check +
  caps + write) is one write-locked transaction. Revocation re-opens findings on non-final invoices and flags final ones;
  `resolution_problems()` is the decision-time guard. Reusable records need authority for their maximum exposure.
* Implemented guardrail list is served by `GET /api/exceptions/policy`; a resolved finding keeps its original row and is
  marked `resolved_by = "memory:<id>"` (the same marker will carry human resolutions in Phase 6).

### 3.6 Decision Engine
* Pure function: `decide(checks, matches, memory_hits, config) → Decision(status, reason_codes, outstanding_issues, next_action)`.
* Precedence: **hard REJECT rules → PENDING rules → APPROVE**. Approval also requires the amount to be within the configured auto-approval limit.
* Explanation is assembled from the check rows (template per reason code). An LLM may rephrase it, but the rephrased text is validated to contain the same figures and status, otherwise the template version is used.

* Implemented as `services/decision_engine.py` + `rules/approval_rules.py` (each finding code is REJECT / BLOCKING /
  OVERRIDABLE; unknown codes default to BLOCKING). Decision-time policy checks (memory still valid, auto-approval limit,
  PO reservation present) are stored as evidence rows. `apply_status()` is the single place an outcome takes effect for
  both the system and reviewers (commit / release reservations, memory uses, duplicate key, tasks, drafts, report, audit).

### 3.7 Review & Communication
* Review tasks state exactly what is needed (e.g. "Confirm ₹15,000 excess over PO-2026-0501 or request credit note").
* Reviewer actions: correct field (before/after recorded), approve, reject (reason required), request information, save resolution to memory (with scope + validity).
* Vendor email drafts built from verified facts only; status `draft → approved → sent` — nothing is sent without explicit human approval (prototype: no SMTP).

### 3.8 Audit & Reporting
* `audit_logs` is append-only (no update/delete paths in the repository layer).
* Every status transition records old status, new status, actor and the evidence pointer.
* Metrics are computed from DB rows at request time — no hardcoded figures.

---

## 4. Technology stack — choices and trade-offs

| Area | Choice | Why / trade-off |
|---|---|---|
| Language | Python 3.12 | Mature OCR/CV/PDF libraries. (3.14 is installed but several wheels lag it.) |
| API | FastAPI + Pydantic v2 | Typed request/response schemas, async SSE for the live run view, auto OpenAPI docs. |
| ORM / migrations | SQLAlchemy 2.0 + Alembic | Same models on SQLite and Postgres; migrations give the Postgres path. |
| DB | SQLite (WAL) → PostgreSQL | Zero-setup for the demo. Money is stored as exact decimal text on SQLite (SQLite has no exact NUMERIC) and as `NUMERIC(18,4)` on Postgres via one `Money` column type. |
| PDF | PyMuPDF | Fast text + word coordinates (evidence locations), page rendering for OCR, encryption/corruption detection. |
| Image CV | OpenCV + Pillow | Quality metrics and preprocessing. |
| OCR | **RapidOCR** (PaddleOCR models on ONNX Runtime) primary; **Tesseract** secondary when the binary exists (it does in Docker) | Full PaddlePaddle is heavy and fragile on Windows; RapidOCR runs the same PP-OCR models via pip only. The `OcrEngine` interface makes engines swappable. |
| LLM | Provider-agnostic `LlmClient` with Gemini and OpenAI adapters + an **offline** adapter | Core logic never depends on a provider; the demo can't be broken by a missing key or rate limit. Structured output validated with Pydantic. |
| Orchestration | **LangGraph** state graphs (adopted after Phase 8; previously an explicit stage runner) | Stages are graph nodes and early stops are conditional edges, so the workflow is declared rather than hand-looped, is inspectable at runtime (`GET /api/workflow/graph`) and extends naturally (e.g. new branches). Human review stays a DB-persisted task rather than an in-process interrupt, so a review can take days and survive restarts. The migration kept every stage body unchanged; the full test suite passed unmodified before LangGraph-specific tests were added. |
| Async processing | In-process worker pool (ThreadPoolExecutor) + job table | Upload returns a job ID immediately; the UI follows progress via SSE. No Redis/Celery to deploy for a prototype. Swap for a queue when scaling. |
| Frontend | React + Vite + TypeScript + Tailwind | The case study grades the UI (live run view + dashboard). React gives full control over a live stage timeline and side-by-side document view; Streamlit's rerun model makes live streaming views awkward. |
| Tests | pytest + FastAPI TestClient | Unit tests per rule/service, integration tests per edge case with expected outputs. |
| Packaging | Docker (backend serves built frontend) | One container = one runnable link for submission. |

---

## 5. Directory structure

```
ap-nexus/  (repo root = this folder)
├── backend/
│   ├── app/
│   │   ├── main.py                  # FastAPI app factory, static frontend mount
│   │   ├── api/routes/              # invoices, jobs, reviews, exceptions, audit, dashboard, config, master_data, demo
│   │   ├── core/                    # config (env), security (RBAC), logging (JSON + redaction)
│   │   ├── db/                      # engine/session, Base, custom column types (Money)
│   │   ├── models/                  # SQLAlchemy models
│   │   ├── schemas/                 # Pydantic request/response + extraction schemas
│   │   ├── repositories/            # DB access (allocation locking lives here)
│   │   ├── workflow/                # LangGraph graphs (graph.py), orchestrator, state, stage definitions
│   │   ├── services/                # ingestion, quality, OCR, extraction, vendor, gst, duplicates, PO/GRN, memory, decision, comms
│   │   ├── rules/                   # financial_rules, tax_rules, approval_rules (pure functions)
│   │   ├── llm/                     # LlmClient interface + gemini/openai/offline adapters, prompt templates
│   │   ├── utils/                   # gstin, money, normalisation, file signatures
│   │   └── seed/                    # load synthetic master data, demo reset
│   ├── migrations/                  # Alembic
│   ├── tests/
│   ├── requirements.txt
│   └── .env.example
├── frontend/                        # React app (Phase 7)
├── data/
│   ├── master/                      # company, vendors, POs, GRNs, users, exception memory seed (JSON)
│   ├── tax_reference/               # HSN/SAC rates (versioned, illustrative)
│   └── sample_invoices/             # generated demo invoices (+ expected outcomes)
├── scripts/                         # invoice generator, seed/reset helpers
├── storage/                         # uploaded documents (git-ignored)
├── docs/
├── docker-compose.yml / Dockerfile
└── README.md
```

---

## 6. Development milestones

| Phase | Deliverable | Depends on | Exit criterion |
|---|---|---|---|
| 1 Foundation | Schema (all tables) + migrations, config, logging, ingestion API with file validation & storage, synthetic master data + seed | — | Upload API accepts valid files, rejects invalid ones with reasons (EC-8); seed data integrity tests pass |
| 2 Document Intelligence | Quality assessment, preprocessing, OCR ladder, LLM + offline structuring, field confidence & evidence, demo invoice generator | 1 | Clean, scanned and degraded sample invoices → JSON with expected fields; unreadable → PENDING (EC-1, EC-2) |
| 3 Compliance | Vendor, GSTIN, HSN/SAC, GST math, arithmetic, duplicates | 2 | EC-3, EC-7 tests pass |
| 4 Reconciliation | PO identification, line/GRN matching, cumulative allocation with locking, bundles | 3 | EC-4, EC-5 + partial delivery + concurrency test pass |
| 5 Exception memory | Storage, retrieval, guardrails, reviewer feedback loop | 4 | EC-6 positive + every guardrail negative test pass |
| 6 Decision & review | Decision engine, explanations, review tasks/actions, vendor drafts | 5 | All 8 edge cases end-to-end through the API |
| 7 Frontend | Dashboard, upload + live run view, queue, details, reconciliation, review, memory, audit, settings | 6 (API) | Demo script runs fully from the UI |
| 8 Hardening | Evaluation report with measured metrics, Docker, deployment, demo rehearsal | 7 | Fresh-clone install works; test report has real numbers |

---

## 7. Assumptions (reference these in the live demo)

1. **Buyer** is a single fictional company, *Nexus Retail Pvt Ltd*, registered in Karnataka (state code 29). Intra-state = supplier in KA.
2. All vendors, POs, GRNs and invoices are **synthetic**. Names are fictional; GSTINs are structurally valid (correct check digit) but not real registrations.
3. **Tax rates are an illustrative, versioned sample dataset**, not an authoritative CBIC rate schedule. Production would load the official schedule.
4. **GST active-status verification is simulated** (labelled `SIMULATED` in every check result). Structural/check-digit validation is real.
5. Currency is INR. Foreign-currency invoices go to PENDING (unsupported) rather than being converted.
6. PO amounts are compared on **taxable value** (pre-GST); tax is validated separately.
7. Default sample policy: unit-price tolerance 2%, quantity tolerance 0%, rounding tolerance ₹1, auto-approval limit ₹5,00,000 — all editable in Settings.
8. Billing above **received** quantity goes to PENDING (await GRN); billing above **PO** quantity/value goes to PENDING by default (configurable to REJECT).
9. Unknown vendor → PENDING (route to vendor onboarding), not REJECTED. Blocked vendor → REJECTED.
10. A GSTIN check-digit failure on a low-confidence OCR read → PENDING (likely misread); on a high-confidence digital text read → REJECTED (invalid GSTIN).
11. Payments are never executed; APPROVED means "placed in the payment queue".
