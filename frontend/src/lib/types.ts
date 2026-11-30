/* Response shapes of the AP Nexus API (backend/app/api/routes/*). Money is a decimal STRING —
   the UI formats it but never does arithmetic on it. */

export type Money = string | null
export type InvoiceStatus = 'PROCESSING' | 'PENDING' | 'APPROVED' | 'REJECTED' | 'SUPERSEDED'
export type StageStatus = 'pending' | 'running' | 'passed' | 'warning' | 'failed' | 'skipped'

export interface User { id: number; username: string; full_name: string; role: 'admin' | 'ap_clerk' | 'reviewer' | 'viewer'; approval_limit: Money }
export interface Persona { username: string; full_name: string; role: User['role']; approval_limit: Money; token: string }

export interface StageState {
  key: string; label: string; status: StageStatus
  started_at?: string | null; finished_at?: string | null; duration_ms?: number | null; summary?: string | null
}

export interface Job {
  id: string; document_id: number; status: string; current_stage: string | null; stages: StageState[]
  error: string | null; created_at: string; started_at: string | null; finished_at: string | null
}

export interface DocumentInfo {
  id: number; original_filename: string; safe_filename: string; sha256: string; file_size: number
  declared_mime: string | null; detected_type: string | null; page_count: number | null; has_text_layer: boolean | null
  source: string; uploaded_by: string | null; uploaded_at: string; validation_status: 'accepted' | 'rejected'
  validation_code: string | null; validation_reason: string | null; corrective_action: string | null
  validation_details: Record<string, unknown>; first_seen_document_id: number | null; quality_report?: Record<string, unknown> | null
}

export interface SnapshotInvoice {
  id: number; public_id: string; status: InvoiceStatus; decision_codes: string[]; invoice_number: string | null
  vendor_name: string | null; grand_total: Money; pipeline: StageState[]
}
export interface JobEvent { id: number; at: string; type: string; stage: string | null; message: string }
export interface JobSnapshot { job: Job; invoices: SnapshotInvoice[]; events: JobEvent[] }

export interface RunItem {
  id: string; status: string; current_stage: string | null; error: string | null; created_at: string
  started_at: string | null; finished_at: string | null; duration_ms: number | null
  document: { id: number; filename: string; type: string | null; pages: number | null; validation_status: string
    validation_code: string | null; validation_reason: string | null; uploaded_by: string | null; source: string } | null
  invoices: { id: number; public_id: string; status: InvoiceStatus; decision_codes: string[]; invoice_number: string | null; grand_total: Money }[]
}

export interface InvoiceListItem {
  id: number; public_id: string; document_id: number; vendor_id: number | null; vendor_name_extracted: string | null
  invoice_number: string | null; invoice_date: string | null; po_number: string | null; currency: string | null
  grand_total: Money; status: InvoiceStatus; decision_codes: string[]; assigned_reviewer: string | null
  created_at: string; is_demo: boolean
}
export interface Page<T> { total: number; items: T[] }

export interface FieldValue {
  value: string | null; raw: string | null; status: string; confidence: number; page: number | null; evidence: string | null
  bbox: number[] | null; method: string | null; confidence_breakdown: Record<string, number>; notes: string[]; verified_by: string | null
}
export interface ExtractedLine {
  line_no: number; description: string | null; item_code: string | null; hsn_sac: string | null; quantity: string | null
  uom: string | null; unit_price: string | null; discount_raw?: string | null; gst_rate: string | null; line_total: string | null
  evidence: string | null; confidence: number | null
}

export interface Check {
  id: number; run_no: number; stage: string; check: string; finding: string | null
  result: 'pass' | 'fail' | 'warn' | 'uncertain' | string; severity: string; message: string
  expected: unknown; actual: unknown; evidence: Record<string, unknown> | null; resolved_by: string | null
}

export interface InvoiceDetail {
  invoice: {
    id: number; public_id: string; status: InvoiceStatus; status_reason: string | null; decision_codes: string[]
    recommended_action: string | null; decided_at: string | null; decided_by: string | null; vendor_id: number | null
    vendor_name: string | null; vendor_gstin: string | null; invoice_number: string | null; invoice_date: string | null
    due_date: string | null; po_number: string | null; currency: string | null; place_of_supply: string | null
    subtotal: Money; taxable_value: Money; cgst: Money; sgst: Money; igst: Money; round_off: Money; grand_total: Money
    extraction_confidence: number | null; extraction_method: string | null; document_type: string | null
    pages: [number | null, number | null]; pipeline: StageState[]; processing_ms: number | null; job_id: string; created_at: string
  }
  line_items: { line_no: number; description: string | null; hsn_sac: string | null; quantity: Money; uom: string | null; unit_price: Money; line_total: Money }[]
  extraction: { fields: Record<string, FieldValue>; line_items: ExtractedLine[]; warnings: string[]; overall_confidence: number; document_type: string | null; corrected_by?: string } | null
  llm: { provider: string | null; model: string | null; tokens_in: number | null; tokens_out: number | null; cached: boolean | null } | null
  text_attempts: { attempt_no: number; method: string; engine: string | null; preprocessing: string[] | null; readability: number | null; confidence: number | null; duration_ms: number | null; success: boolean; error: string | null }[]
  document: DocumentInfo
  checks: Check[]
  duplicates: { matched_invoice_id: number; matched_public_id: string; classification: string; score: number; signals: Record<string, unknown> }[]
  duplicate_of_id: number | null
  vendor_suggestion: Record<string, unknown> | null
}

export interface ReportRow { id: number; stage: string; check: string; finding: string | null; result: string; severity: string; message: string; resolved_by: string | null; category: 'reject' | 'blocking' | 'overridable' | null }
export interface DecisionReport {
  status: string; decided_by: string; decided_at: string; run_no: number; explanation: string; recommended_action: string
  open_codes: string[]
  summary: { checks: number; passed: number; failed: number; warnings: number; uncertain: number; resolved: number }
  validations: { passed: ReportRow[]; failed: ReportRow[]; uncertain: ReportRow[] }
  matched: { vendor: { id: number; code: string; name: string } | null; po: string | null; grn_ids: number[]; allocation: { status: string; amount: string } | null }
  memory_used: string[]; review_task_id: number | null; extraction_confidence: number | null
}
export interface Decision {
  invoice_id: number; public_id: string; status: InvoiceStatus; codes: string[]; explanation: string | null
  recommended_action: string | null; decided_by: string | null; decided_at: string | null; report: DecisionReport | null
}

export interface LineComparison {
  invoice_line_no: number; description: string; match: string; method: string | null; confidence: number | null
  po_lines: { po_item_id: number; line_no: number; description: string; qty_per_unit?: string; po_qty: string; po_price: string }[]
  invoice_qty: string | null; invoice_price: string | null; po_price: string | null; price_variance_pct: string | null
  billed_qty_by_item: Record<string, string>; received_by_item?: Record<string, string>; note: string | null
  aggregated?: boolean; invoice_lines?: { line_no: number; description: string; quantity: string; uom: string; printed_unit_price: string; effective_unit_price: string; discount: string | null; line_total: string }[]
  [k: string]: unknown
}
export interface Reconciliation {
  invoice_id: number
  reconciliation: null | {
    status: string; po_identification: string | null; match_type: string | null; po_value: Money; previously_allocated: Money
    this_invoice_at_po_price: Money; remaining_after: Money; mapping_confidence: number | null; summary: string | null; lines: LineComparison[]
    excess_over_po: string; balance_reserved: boolean; allocation_status: string | null
  }
  reason?: string
  po: null | {
    po_number: string; status: string; taxable_total: Money; currency: string; price_tolerance_pct: Money
    lines: { po_item_id: number; line_no: number; item_code: string | null; description: string; hsn_sac: string | null; quantity: string; uom: string; unit_price: string }[]
    receipts: { grn_number: string; receipt_date: string; status: string; items: { po_item_id: number; received: string; accepted: string }[] }[]
    allocations: { invoice_id: number; public_id: string; invoice_number: string | null; status: string; amount: string; amount_at_po_price: string; line_quantities: Record<string, string> }[]
  }
}

export interface ReviewTask {
  id: number; task_type: string; title: string; status: 'open' | 'in_progress' | 'resolved'; priority: string; priority_rank: number
  assigned_to: string | null; reason_codes: string[]; required_actions: string[]; description: string | null
  created_at: string; resolved_at: string | null
  invoice: { id: number; public_id: string; status: InvoiceStatus; invoice_number: string | null; vendor: string | null; grand_total: Money; po_number: string | null } | null
}
export interface HumanReviewRow {
  id: number; action: string; reviewer: string; reason: string | null; system_status: string | null; system_codes: string[]
  final_status: string | null; field_corrections: { field: string; label: string; before: unknown; after: unknown; before_confidence?: number | null }[]; at: string
}

export interface Communication {
  id: number; invoice_id: number; vendor_id: number | null; template: string | null; recipient: string | null; subject: string
  body: string; status: 'draft' | 'approved' | 'discarded' | string; created_by: string | null; approved_by: string | null
  approved_at: string | null; created_at: string; updated_at: string | null
  kind: 'request' | 'rejection'; edited_by: string | null; outdated: boolean; outdated_reason: string | null
  codes: string[]; current_codes: string[] | null; notes: string[]; discarded_reason: string | null; recipient_set_by: string | null
}

export interface PaymentItem {
  id: number; public_id: string; invoice_number: string | null; vendor: string | null; grand_total: Money; due_date: string | null
  approved_by: string | null; approved_at: string | null; hold: boolean; hold_reason: string | null
}
export interface PaymentQueue { note: string; count: number; total: string; on_hold: number; total_on_hold: string; items: PaymentItem[] }

export interface Metrics {
  invoices_total: number; by_status: Record<string, number>; approved: number; pending: number; rejected: number
  duplicates_detected: { confirmed: number; probable: number }; uploads_rejected: number
  extraction_success_rate: number | null; avg_processing_ms: number | null; review_backlog: number
  total_invoice_value: string; amount_awaiting_approval: string; amount_approved: string
  top_findings: { code: string; count: number }[]; memory_applications: number; drafts_awaiting_approval: number; audit_events: number
  value_by_status: Record<string, string>; payment_holds: number; processing_errors: number
  stage_outcomes: { key: string; label: string; passed: number; warning: number; failed: number; skipped: number; other: number }[]
  vendor_exceptions: { vendor: string; vendor_id: number | null; invoices: number; with_exceptions: number; rejected: number; value: string }[]
}

export interface MemoryRecord {
  id: number; label: string | null; exception_type: string; vendor_id: number; item_code: string | null; item_description: string | null
  hsn_sac: string | null; po_number: string | null; source_invoice_ref: string | null; currency: string
  original_values: Record<string, unknown>; approved_values: Record<string, unknown>; resolution: string; reason: string
  contract_reference: string | null; reviewer: string; approved_at: string; valid_from: string; valid_to: string | null
  reusable: boolean; scope: Record<string, unknown>; status: string; times_used: number; last_used_at: string | null; origin: string
  max_quantity: Money; max_variance_value: Money; revoked_at: string | null; revoked_by: string | null; revoke_reason: string | null
  utilisation: Record<string, unknown> | null
}
export interface MemoryUsage {
  id: number; label: string; status: string; times_used: number; last_used_at: string | null; utilisation: Record<string, unknown>
  ledger: { invoice_id: number; invoice: string; status: string; quantity: string; unit_price: string; po_unit_price: string; variance_value: string; note: string | null; at: string }[]
  history: { at: string; event: string; message: string; invoice_id: number | null; invoice: string | null }[]
  revoked: { at: string; by: string; reason: string } | null
}
export interface MemoryPolicy { guardrails: string[] | Record<string, unknown>[]; enabled: boolean; auto_apply: boolean; eligible_types: string[]; never_eligible: string[]; default_validity_days: number }

export interface AuditEntry { id: number; invoice_id: number | null; document_id: number | null; job_id: string | null; event_type: string; stage: string | null; actor: string; message: string; data: Record<string, unknown> | null; created_at: string }
export interface ConfigEntry { key: string; value: unknown; value_type: string; category: string; description: string; version: number; changed_by: string; change_reason: string | null; created_at: string }
export interface Vendor { id: number; vendor_code: string; legal_name: string; trade_name: string | null; gstin: string | null; state_code: string; email: string | null; status: string; status_reason: string | null; approved_currency: string; risk_level: string; payment_terms_days: number | null; bank_account_masked: string | null }
export interface Sample { file: string; scenario: string | null; expected_status: string | null; notes: string | null; size: number }
export interface LlmStatus { primary: string; fallbacks: string; enabled: boolean; providers: { provider: string; calls: number; failures: number; tokens_today: number; remaining_tokens_this_minute: number | null; cooling_down_s: number; last_error: string | null }[]; cache_enabled: boolean }
