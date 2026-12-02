# AP Nexus — API Design

Base path `/api`. JSON everywhere except uploads (`multipart/form-data`) and the event stream (SSE).
Interactive docs at `/docs` (OpenAPI) when the server runs.

**Auth (prototype):** header `X-User-Token: <token>`; users and roles are seeded from `data/master/users.json`
(dev tokens only). Roles: `viewer` (read), `ap_clerk` (upload, read), `reviewer` (review actions up to their
approval limit), `admin` (settings, demo reset). Read endpoints accept any role.

Legend: ✅ implemented · 🔜 planned phase

## Health & jobs
| Method | Path | Purpose | |
|---|---|---|---|
| GET | `/api/health` | Liveness + DB check | ✅ P1 |
| GET | `/api/llm/status` | Providers, calls, tokens today, remaining per-minute budget, cooldowns | ✅ P2 |
| GET | `/api/jobs/{job_id}` | Job status + per-stage progress. Status: `queued`, `running`, `completed`, `completed_with_errors` (one or more invoices in the file hit a processing error; the rest finished), `failed`, `rejected` | ✅ P1 |
| GET | `/api/jobs/{job_id}/events` | Server-Sent Events stream of job snapshots (live run view) | ✅ P2 |
| GET | `/api/jobs/{job_id}/snapshot` | Job + stages + invoices + events in one call | ✅ P2 |
| GET | `/api/jobs?limit=` | Run history: recent jobs with document, duration and resulting invoices/decisions | ✅ P7 |

## Documents & invoices
| Method | Path | Purpose | |
|---|---|---|---|
| POST | `/api/invoices/upload` | Upload one file → 202 `{document, job}` or 422 with rejection reason | ✅ P1 |
| POST | `/api/invoices/bulk-upload` | Upload many files → per-file result | ✅ P1 |
| GET | `/api/documents` | List uploaded documents (incl. rejected uploads) | ✅ P1 |
| GET | `/api/documents/{document_id}` | Document metadata + validation result | ✅ P1 |
| GET | `/api/documents/{document_id}/file` | Original file (for side-by-side view) | ✅ P1 |
| GET | `/api/invoices` | Queue: filter by status, vendor, PO, exception; search | ✅ P1 (empty until P2) |
| GET | `/api/invoices/{id}` | Full invoice: fields with confidence/evidence, line items, OCR attempts, quality report, checks, duplicate links, `vendor_suggestion` (unverified hint, `used_for_verification: false`) | ✅ P2/P3 |
| GET | `/api/invoices/{id}/extraction-text` | The text the extraction saw (for evidence checks) | ✅ P2 |
| GET | `/api/invoices/{id}/document` | Original document for that invoice | ✅ P2 |
| POST | `/api/invoices/{id}/retry-extraction` | Re-run the pipeline; earlier records kept as SUPERSEDED | ✅ P2 |
| POST | `/api/documents/{id}/reprocess` | Same, by document | ✅ P2 |

## Verification & matching (re-runnable pieces of the pipeline)
| Method | Path | |
|---|---|---|
| POST | `/api/invoices/{id}/validate` | 🔜 P3 |
| GET | `/api/invoices/{id}/checks` | Every check with result, severity, finding, expected vs actual | ✅ P3 |
| POST | `/api/invoices/{id}/match-po` | 🔜 P4 |
| POST | `/api/invoices/{id}/match-grn` | 🔜 P4 |
| GET | `/api/invoices/{id}/reconciliation` | Line-by-line 3-way match, PO lines, GRNs, every allocation on the PO (cumulative utilisation); `excess_over_po`, `balance_reserved`, `allocation_status` (computed server-side) | ✅ P4/P7 |
| GET | `/api/reconciliations` | Matching center: latest stored 3-way result per invoice, open/resolved PO-GRN findings, excess over PO | ✅ P7 |

## Decisions
| Method | Path | |
|---|---|---|
| POST | `/api/invoices/{id}/decision` | Re-apply the decision rules to current evidence (reviewer/admin; PENDING only, claimed like reviewer actions). Never approves when a stage did not run (`PIPELINE_INCOMPLETE`) or crashed (`PROCESSING_ERROR`) ✅ P6 |
| GET | `/api/invoices/{id}/decision` | Status, explanation, recommended action, full decision report ✅ P6 |
| GET | `/api/rules` | Read-only rules catalogue: category (reject / blocking / overridable), label, actions per finding code ✅ P7 |

## Human review & communication
| Method | Path | |
|---|---|---|
| GET | `/api/reviews?status=open\|in_progress\|resolved\|active\|all` | Review tasks with invoice summary, priority + numeric `priority_rank` (1 = most urgent; sort key), suggested assignee ✅ P6/P7 |
| GET | `/api/reviews/{id}` | Task + decision report + review history + communications ✅ P6 |
| POST | `/api/reviews/{id}/correct-fields` | Corrections (validated; before/after recorded) → new evidence run → decision ✅ P6 |
| POST | `/api/invoices/{id}/confirm-not-duplicate` | Reviewer clears a probable duplicate (reason required); PO reservation attempted transactionally; stays PENDING ✅ P4 |
| POST | `/api/reviews/{id}/approve` | `{reason, expected_codes?}`. Reason required; only overridable findings; approval limit ≥ total (403 audited); memory guard; PO reservation ensured. The invoice is claimed first and every guard re-run on the locked row; findings not in `expected_codes` (or not open at pre-check) → 409; one action wins ✅ P6 |
| POST | `/api/reviews/{id}/reject` | Reason required; claimed like approve (concurrent action → 409); releases reservation, memory uses, duplicate key; rejection draft supersedes the request draft ✅ P6 |
| POST | `/api/reviews/{id}/release-hold` | Release a payment hold (task `MEMORY_REVOKED_AFTER_FINAL`): reason required; reviewer/admin whose approval limit covers the amount (403 audited); claimed atomically (second release → 409); review record + `payment_hold_released` audit ✅ P7 |
| POST | `/api/reviews/{id}/request-information` | Updates the vendor draft with the reviewer's message; task → in_progress ✅ P6 |
| GET | `/api/communications?invoice_id=&status=` · PATCH `/api/communications/{id}` | List / edit drafts. Each carries `kind`, `edited_by` (a person owns the wording — never regenerated), `outdated` + `outdated_reason` (stale: findings changed after the edit), `codes` / `current_codes`, `notes`, `discarded_reason` ✅ P6/P7 |
| POST | `/api/communications/{id}/discard` | Discard a draft ✅ P6 |
| POST | `/api/communications/{id}/approve` | Human approval (recipient required; a **stale** draft is refused with 409 until a person re-edits it — re-editing subject/body clears the flag); ready to send — never sent automatically ✅ P6/P7 |

## Exception memory
| Method | Path | |
|---|---|---|
| GET | `/api/exceptions` | ✅ P1 (list seed records) |
| GET | `/api/exceptions/{id}` | ✅ P1 |
| GET | `/api/exceptions/policy` | Guardrails, eligible / never-eligible types, auto-apply setting | ✅ P5 |
| POST | `/api/exceptions` | Reviewer saves a PRICE_VARIANCE resolution (reason; reusable opt-in; ceiling ≤ reviewed price; validity ≤ 2 years; optional `max_quantity` / `max_variance_value` caps; `open_ended` admin-only; 403 if exposure exceeds the reviewer's approval limit; 409 on overlap) | ✅ P5 |
| GET | `/api/exceptions/{id}/usage` | Cap utilisation, usage ledger (active/released/invalidated/replaced/final_flagged), audit history, revocation details | ✅ P5 |
| GET | `/api/invoices/{id}/memory` | Retrieval results for an invoice: candidates, guardrail reasons, applied record | ✅ P5 |
| POST | `/api/exceptions/{id}/revoke` | Retire a record (reason required); returns re-opened and flagged-final invoices | ✅ P5 |

## Master data, config, audit, reporting
| Method | Path | |
|---|---|---|
| GET | `/api/vendors`, `/api/purchase-orders`, `/api/purchase-orders/{po_number}`, `/api/tax-reference` | ✅ P1 |
| GET | `/api/config` | Active configuration ✅ P1 |
| PUT | `/api/config/{key}` | New version (admin) ✅ P1 |
| GET | `/api/audit` , `/api/audit/{invoice_id}` | ✅ P1 |
| GET | `/api/dashboard/metrics` | Counts, values, duplicates, extraction success, processing time, backlog, top findings; `value_by_status`, `payment_holds`, `processing_errors`, `stage_outcomes`, `vendor_exceptions` — all from DB ✅ P6/P7 |
| GET | `/api/payments/queue` | Approved invoices awaiting payment (never paid automatically); per item `hold` / `hold_reason` when an exception-memory record behind the approval was revoked afterwards; `on_hold`, `total_on_hold` ✅ P6 |
| GET | `/api/invoices/{id}/reviews` | Append-only reviewer action history ✅ P6 |
| GET | `/api/reports` | 🔜 P8 |
| POST | `/api/demo/reset` | Wipe transactional data, re-seed master data (admin) ✅ P1 |
| POST | `/api/demo/seed-history` | Idempotently process EC-4 invoices 1 and 2 as demo history (admin; refused in prod) ✅ P4 |
| GET | `/api/demo/samples` · POST `/api/demo/samples/{file}` | List the synthetic demo set; submit one through the normal ingestion + pipeline (manifest files only; refused in prod) ✅ P7 |
| GET | `/api/workflow/graph` | Active workflow description (document + invoice stages, routing, Mermaid); the engine depends on deployment profile ✅ |
| POST | `/api/gate/login` · GET `/api/gate/logout` | Shared demo-password gate (only when `APN_DEMO_PASSWORD` is set): everything except `/api/health` requires the gate cookie ✅ |
| GET | `/api/dev/personas` | Seeded dev users + tokens for the dashboard's role switcher (404 in prod or when `APN_REQUIRE_AUTH=true`) ✅ P7 |
| GET | `/` and client routes | Built dashboard (`frontend/dist`) served by FastAPI with SPA fallback (same origin as the API) ✅ P7 |

## Upload response contract

`202 Accepted`
```json
{
  "document": {"id": 12, "original_filename": "inv_0042.pdf", "detected_type": "pdf",
               "page_count": 1, "sha256": "…", "validation_status": "accepted",
               "warnings": [], "first_seen_document_id": null},
  "job": {"id": "6f0c…", "status": "queued", "stages": [{"name": "ingest", "status": "passed"}, …]}
}
```

`422 Unprocessable Entity` (EC-8 — document rejected as an upload, **no invoice or financial decision is created**)
```json
{
  "document": {"id": 13, "validation_status": "rejected",
               "validation_reason": "PDF is password-protected",
               "corrective_action": "Ask the vendor to resend the invoice without a password.",
               "error_code": "FILE_ENCRYPTED"}
}
```
