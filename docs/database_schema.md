# AP Nexus — Database Schema

SQLite (WAL mode, foreign keys ON) for the prototype; identical models on PostgreSQL via Alembic.
Money columns use the `Money` type: exact decimal text on SQLite, `NUMERIC(18,4)` on Postgres.
Sums are computed in Python `Decimal`, never with float SQL aggregation.

## 1. ER diagram

```mermaid
erDiagram
    VENDORS ||--o{ PURCHASE_ORDERS : issues
    PURCHASE_ORDERS ||--|{ PO_ITEMS : contains
    PURCHASE_ORDERS ||--o{ GOODS_RECEIPTS : "received via"
    GOODS_RECEIPTS ||--|{ GOODS_RECEIPT_ITEMS : contains
    PO_ITEMS ||--o{ GOODS_RECEIPT_ITEMS : "received as"

    INVOICE_DOCUMENTS ||--o{ INVOICES : "contains (1..n per file)"
    INVOICE_DOCUMENTS ||--o{ PROCESSING_JOBS : "processed by"
    INVOICE_DOCUMENTS ||--o{ EXTRACTION_RESULTS : "extraction attempts"
    VENDORS ||--o{ INVOICES : bills
    INVOICES ||--o{ INVOICE_ITEMS : contains
    PO_ITEMS ||--o{ INVOICE_ITEMS : "matched to"
    INVOICES ||--o{ INVOICE_CHECKS : "validated by"
    INVOICES ||--o{ DUPLICATE_MATCHES : "compared with"
    INVOICES ||--o{ RECONCILIATION_RESULTS : "reconciled"
    PURCHASE_ORDERS ||--o{ RECONCILIATION_RESULTS : against
    PURCHASE_ORDERS ||--o{ PO_ALLOCATIONS : "balance used by"
    INVOICES ||--o| PO_ALLOCATIONS : "holds at most one"

    INVOICES ||--o{ REVIEW_TASKS : raises
    REVIEW_TASKS ||--o{ HUMAN_REVIEWS : "actioned by"
    USERS ||--o{ HUMAN_REVIEWS : performs
    HUMAN_REVIEWS ||--o| EXCEPTION_MEMORY : "may create"
    VENDORS ||--o{ EXCEPTION_MEMORY : "scoped to"
    INVOICES ||--o{ VENDOR_COMMUNICATIONS : drafts
    INVOICES ||--o{ AUDIT_LOGS : "history"
    TAX_REFERENCE_DATA }o--o{ INVOICE_ITEMS : "rate lookup (by HSN + date)"
```

## 2. Tables

| Table | Purpose | Key columns / constraints |
|---|---|---|
| `vendors` | Vendor master | `vendor_code` UQ, `gstin` UQ, `legal_name`, `aliases` JSON, `state_code`, `status` (active/inactive/blocked), `bank_account_last4`, `bank_ifsc`, `approved_currency`, `risk_level` |
| `purchase_orders` | PO header | `po_number` UQ, `vendor_id` FK, `po_date`, `status` (open/closed/cancelled), `currency`, `taxable_total`, `price_tolerance_pct` (nullable override) |
| `po_items` | PO lines | `po_id` FK, `line_no` (UQ with po), `item_code`, `description`, `hsn_sac`, `quantity`, `uom`, `unit_price`, `gst_rate` |
| `goods_receipts` | GRN header | `grn_number` UQ, `po_id` FK, `receipt_date`, `status` |
| `goods_receipt_items` | GRN lines | `grn_id` FK, `po_item_id` FK, `received_qty`, `accepted_qty` |
| `invoice_documents` | Every uploaded file (valid or not) | `sha256` (indexed), `original_filename`, `storage_path`, `detected_type`, `page_count`, `source`, `validation_status` (accepted/rejected), `validation_reason`, `validation_details` JSON, `quality_report` JSON, `first_seen_document_id` (same bytes seen before) |
| `processing_jobs` | Async job tracking for the live view | `id` (uuid), `document_id` FK, `status`, `current_stage`, `stages` JSON, timestamps, `error` |
| `invoices` | One row per invoice found in a document | `public_id` UQ, `document_id` FK, `page_start/end`, `vendor_id` FK, `invoice_number(_normalized)`, dates, `po_number`, money fields (subtotal…grand_total), `status`, `decision_codes` JSON, `duplicate_of_id` FK self, **`payable_key` UQ nullable** |
| `invoice_items` | Extracted lines | `invoice_id` FK, `line_no`, `description`, `hsn_sac`, `quantity`, `unit_price`, `gst_rate`, `line_total`, `matched_po_item_id` FK |
| `extraction_results` | Every extraction attempt | `document_id` FK, `invoice_id` FK nullable, `attempt_no`, `method`, `engine`, `text_quality`, `fields` JSON (value, confidence, page, evidence, bbox, method, verified_by), `success`, `error` |
| `invoice_checks` | Evidence rows behind the decision | `invoice_id` FK, `run_no`, `stage`, `check_code`, `result` (pass/fail/warn/uncertain/skipped), `severity`, `message`, `expected` JSON, `actual` JSON, `evidence` JSON |
| `duplicate_matches` | Links between duplicate submissions | `invoice_id` FK, `matched_invoice_id` FK, `classification` (confirmed/probable), `score`, `signals` JSON |
| `reconciliation_results` | 3-way match outcome | `invoice_id` FK, `po_id` FK, `grn_ids` JSON, `match_type`, `status`, `po_value`, `previously_allocated`, `this_invoice`, `remaining_after`, `line_comparisons` JSON, `mapping_confidence` |
| `po_allocations` | Cumulative PO consumption | `po_id` FK, **`invoice_id` UQ**, `amount`, `line_quantities` JSON, `status` (reserved/committed/released) |
| `exception_memory` | Reusable human resolutions | `exception_type`, `vendor_id` FK, `item_code`, `hsn_sac`, `po_number`, `original_values` JSON, `approved_values` JSON, `currency`, `resolution`, `reason`, `contract_reference`, `reviewer`, `approved_at`, `valid_from/to` (no end = open-ended), `reusable`, `scope` JSON, `max_quantity`, `max_variance_value`, `status` (active/revoked), `revoked_at/by/reason`, `times_used` (derived from active ledger rows), `source_review_id` |
| `exception_memory_usages` | Usage ledger (one row per record × invoice × PO item) | `memory_id` FK, `invoice_id` FK, `check_id`, `po_item_id` (UQ with memory+invoice), `quantity`, `unit_price`, `po_unit_price`, `variance_value`, `status` (active/released/invalidated/replaced/final_flagged), `note` |
| `review_tasks` | Work items for humans | `invoice_id` FK, `task_type`, `title`, `description`, `required_actions` JSON, `priority`, `status`, `assigned_to`, `resolved_at` |
| `human_reviews` | Append-only reviewer actions | `review_task_id` FK, `invoice_id` FK, `reviewer_id` FK, `action`, `reason`, `field_corrections` JSON (before/after), `system_status`, `final_status`, `memory_id` FK |
| `audit_logs` | Append-only event log | `invoice_id`, `document_id`, `job_id`, `event_type`, `stage`, `actor`, `message`, `data` JSON, `created_at` |
| `vendor_communications` | Email drafts | `invoice_id` FK, `vendor_id` FK, `template`, `recipient`, `subject`, `body`, `status` (draft/approved/sent/discarded), `created_by`, `approved_by` |
| `tax_reference_data` | Versioned HSN/SAC rates | `code`, `code_type`, `description`, `gst_rate`, `cess_rate`, `effective_from`, `effective_to`, `dataset_version` |
| `system_configurations` | Versioned business settings | `key`, `value` JSON, `version`, `is_active`, `changed_by`, `change_reason` — every change inserts a new version |
| `users` | Reviewer/admin identities for RBAC | `username` UQ, `role` (admin/ap_clerk/reviewer/viewer), `approval_limit`, `api_token_hash` |

## 3. Integrity rules enforced by the schema

* **No second payable record for a duplicate**: `invoices.payable_key = "<vendor_id>|<normalised invoice no>|<fiscal year>"` is unique; it is only set for non-duplicate invoices, so a re-submission physically cannot become payable twice.
* **An invoice is counted against a PO once**: `po_allocations.invoice_id` is unique.
* **Concurrency**: allocation runs in a write-locked transaction (SQLite `BEGIN IMMEDIATE`, Postgres `SELECT … FOR UPDATE` on the PO row).
* **History is append-only**: `audit_logs`, `human_reviews`, `invoice_checks` (new `run_no` per re-evaluation) and `system_configurations` (new version per change) are never updated in place.
* **Original document retained**: `invoices.document_id` is non-null; files are stored by content hash and never overwritten.
