import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, BrainCircuit, CheckCircle2, ChevronDown, Copy, FileSearch, History, Mail, ScanText, ShieldCheck, UserCheck, UserRoundPlus } from 'lucide-react'
import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { DecisionSummary, UploadWarnings } from '../components/Decision'
import { DocumentViewer } from '../components/DocumentViewer'
import { ReconciliationView, resolvedLabel } from '../components/ReconciliationView'
import { ReviewActions } from '../components/ReviewActions'
import { StageTimeline } from '../components/StageTimeline'
import { DraftCard } from '../components/Drafts'
import { MasterDataOnboard } from '../components/MasterDataOnboard'
import { Badge, Button, Card, CodeChip, Confidence, Empty, ErrorState, KV, Loading, PageHeader, StageIcon, StatusBadge, Table, Tabs, Td, Th, cx } from '../components/ui'
import { api } from '../lib/api'
import { date, dateTime, duration, humanize, inr, num, show } from '../lib/format'
import { useSession } from '../lib/session'
import type { AuditEntry, Check, Communication, Decision, FieldValue, HumanReviewRow, InvoiceDetail as Detail, ReviewTask } from '../lib/types'

type Tab = 'fields' | 'checks' | 'match' | 'duplicates' | 'review' | 'audit' | 'pipeline'

const FIELD_GROUPS: { title: string; keys: string[] }[] = [
  { title: 'Invoice', keys: ['invoice_number', 'invoice_date', 'due_date', 'po_number', 'currency', 'place_of_supply'] },
  { title: 'Parties', keys: ['vendor_name', 'vendor_gstin', 'buyer_gstin'] },
  { title: 'Amounts', keys: ['subtotal', 'taxable_value', 'discount', 'freight', 'cgst', 'sgst', 'igst', 'round_off', 'grand_total'] },
]
const MONEY = new Set(['subtotal', 'taxable_value', 'discount', 'freight', 'cgst', 'sgst', 'igst', 'round_off', 'grand_total'])

export default function InvoiceDetail() {
  const id = Number(useParams().id)
  const [tab, setTab] = useState<Tab>('fields')
  const [onboarding, setOnboarding] = useState(false)
  const { can } = useSession()
  const detail = useQuery({ queryKey: ['invoice', id], queryFn: () => api.get<Detail>(`/invoices/${id}`),
    refetchInterval: (q) => (q.state.data?.invoice.status === 'PROCESSING' ? 1500 : false) })
  const decision = useQuery({ queryKey: ['decision', id], queryFn: () => api.get<Decision>(`/invoices/${id}/decision`) })
  const tasks = useQuery({ queryKey: ['reviews', 'active'], queryFn: () => api.get<{ items: ReviewTask[] }>('/reviews?status=active').then((r) => r.items) })
  const comms = useQuery({ queryKey: ['comms', id], queryFn: () => api.get<{ items: Communication[] }>(`/communications?invoice_id=${id}`).then((r) => r.items) })
  const reviews = useQuery({ queryKey: ['invoice-reviews', id], queryFn: () => api.get<{ history: HumanReviewRow[] }>(`/invoices/${id}/reviews`).then((r) => r.history) })

  if (detail.isLoading) return <Card><Loading rows={8} /></Card>
  if (detail.error) return <ErrorState error={detail.error} onRetry={() => detail.refetch()} />
  const d = detail.data!
  const inv = d.invoice
  const mine = (tasks.data ?? []).filter((t) => t.invoice?.id === id)
  const reviewTask = mine.find((t) => t.task_type !== 'MEMORY_REVOKED_AFTER_FINAL') ?? null
  const holdTask = inv.status === 'APPROVED' ? mine.find((t) => t.task_type === 'MEMORY_REVOKED_AFTER_FINAL') ?? null : null
  const issues = d.checks.filter((c) => c.result !== 'pass' && c.finding && !c.resolved_by).length
  const drafts = comms.data ?? []

  return (
    <>
      <PageHeader
        crumbs={<Link to="/invoices" className="inline-flex items-center gap-1 hover:underline"><ArrowLeft className="size-3.5" />Invoice queue</Link>}
        title={<span className="flex flex-wrap items-center gap-3">{inv.invoice_number ?? <span className="italic text-ink-3">No invoice number</span>}<StatusBadge status={inv.status} hold={!!holdTask} size="lg" /></span>}
        subtitle={<span>{inv.public_id} · {decision.data?.report?.matched.vendor ? `${decision.data.report.matched.vendor.code} ${decision.data.report.matched.vendor.name}` : inv.vendor_name ? `${inv.vendor_name} (as printed, not verified)` : 'vendor not identified'} · <span className="font-medium text-ink num">{inr(inv.grand_total)}</span>{inv.po_number && <> · {inv.po_number}</>} · {d.document.original_filename}{inv.pages[0] ? ` (p. ${inv.pages[0]}${inv.pages[1] && inv.pages[1] !== inv.pages[0] ? `–${inv.pages[1]}` : ''})` : ''}</span>}
        actions={<div className="flex flex-wrap items-center gap-2">
          {can('admin') && !inv.vendor_id && <Button icon={<UserRoundPlus className="size-4" />} onClick={() => setOnboarding(true)}>Create vendor & PO</Button>}
          <ReviewActions detail={d} decision={decision.data} taskId={reviewTask?.id ?? null} holdTaskId={holdTask?.id ?? null} />
        </div>}
      />

      <UploadWarnings doc={d.document} />
      {onboarding && <MasterDataOnboard detail={d} onClose={() => setOnboarding(false)} />}
      <div className="grid gap-5 xl:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
        <Card title="Decision & evidence" subtitle="Assembled by the deterministic decision engine from the recorded checks — nothing here is generated free-text">
          {decision.isLoading && <Loading rows={4} />}
          {decision.error && <ErrorState error={decision.error} />}
          {decision.data && <DecisionSummary decision={decision.data} hold={!!holdTask} holdReason={holdTask?.description} />}
        </Card>
        <div className="space-y-5">
          <Card title="Key facts">
            <KV cols={2} items={[
              ['Invoice date', date(inv.invoice_date)], ['Due date', date(inv.due_date)],
              ['Taxable value', <span key="tv" className="num">{inr(inv.taxable_value)}</span>],
              ['GST', <span key="gst" className="num">{inv.igst ? `IGST ${inr(inv.igst)}` : inv.cgst || inv.sgst ? `CGST ${inr(inv.cgst)} + SGST ${inr(inv.sgst)}` : '—'}</span>],
              ['Vendor GSTIN', <span key="gstin" className="font-mono text-[12.5px]">{inv.vendor_gstin ?? '—'}</span>], ['Place of supply', inv.place_of_supply ?? '—'],
              ['Extraction', <span key="ex" className="flex items-center gap-2"><Confidence value={inv.extraction_confidence} />{inv.extraction_method && <span className="truncate text-[12px] text-ink-3">{inv.extraction_method}</span>}</span>],
              ['Processing time', duration(inv.processing_ms)],
            ]} />
          </Card>
          {reviewTask && (
            <Card title={<span className="flex items-center gap-2"><UserCheck className="size-4" />Review task #{reviewTask.id}</span>}
              actions={<Badge tone={reviewTask.priority === 'high' ? 'serious' : 'neutral'}>{reviewTask.priority} priority</Badge>}>
              <p className="text-[13.5px] font-medium text-ink">{reviewTask.title}</p>
              <p className="mt-1 text-[12.5px] text-ink-3">Suggested reviewer: {reviewTask.assigned_to ?? '—'} (lowest approval limit that covers the amount) · {reviewTask.status.replace('_', ' ')}</p>
              <ul className="mt-2 list-disc space-y-0.5 pl-5 text-[13px] text-ink-2">{reviewTask.required_actions.map((a) => <li key={a}>{a}</li>)}</ul>
            </Card>
          )}
          {d.vendor_suggestion && (
            <Card title="Unverified vendor suggestion">
              <p className="text-[13px] text-ink-2">{String(d.vendor_suggestion.vendor_code)} {String(d.vendor_suggestion.legal_name)} — {String(d.vendor_suggestion.basis ?? '')}</p>
              <p className="mt-1 text-[12px] text-ink-3">A hint for the reviewer only; never used to verify or approve.</p>
            </Card>
          )}
        </div>
      </div>

      <div className="mt-5">
        <Tabs<Tab> value={tab} onChange={setTab} tabs={[
          { key: 'fields', label: 'Document & extracted fields' },
          { key: 'checks', label: 'Checks', count: issues || null },
          { key: 'match', label: 'PO / GRN match' },
          { key: 'duplicates', label: 'Duplicates & memory' },
          { key: 'review', label: 'Reviews & vendor emails', count: drafts.filter((c) => c.status === 'draft').length || null },
          { key: 'audit', label: 'Audit trail' },
          { key: 'pipeline', label: 'Pipeline' },
        ]} />
        <div className="pt-5">
          {tab === 'fields' && <FieldsTab d={d} />}
          {tab === 'checks' && <ChecksTab checks={d.checks} pipelineOrder={inv.pipeline.map((p) => p.key)} />}
          {tab === 'match' && <ReconciliationView invoiceId={id} checks={d.checks} />}
          {tab === 'duplicates' && <DuplicatesTab d={d} />}
          {tab === 'review' && <ReviewTab history={reviews.data} historyLoading={reviews.isLoading} drafts={drafts} draftsLoading={comms.isLoading} />}
          {tab === 'audit' && <AuditTab id={id} />}
          {tab === 'pipeline' && (
            <div className="grid gap-5 lg:grid-cols-2">
              <Card title="Invoice pipeline" subtitle="Executed as a LangGraph state graph"><GraphRoute id={id} /><StageTimeline stages={inv.pipeline} /></Card>
              <Card title="Text extraction attempts" subtitle="Native text layer or OCR ladder (with preprocessing and retries)" padded={false}>
                <Table>
                  <thead><tr><Th>#</Th><Th>Method</Th><Th>Preprocessing</Th><Th right>Readability</Th><Th right>Time</Th></tr></thead>
                  <tbody>{d.text_attempts.map((a) => (
                    <tr key={a.attempt_no}><Td className="num">{a.attempt_no}</Td><Td>{a.method}{a.engine ? ` · ${a.engine}` : ''}{!a.success && <Badge tone="bad" className="ml-1">failed</Badge>}</Td>
                      <Td className="text-ink-2">{a.preprocessing?.join(', ') || '—'}</Td><Td right><Confidence value={a.readability} compact /></Td><Td right>{duration(a.duration_ms)}</Td></tr>
                  ))}</tbody>
                </Table>
                {d.llm && <p className="border-t border-line px-5 py-3 text-[12.5px] text-ink-3">Structuring: {d.llm.provider ?? 'offline rule parser'}{d.llm.model ? ` / ${d.llm.model}` : ''}{d.llm.tokens_in ? ` · ${d.llm.tokens_in}+${d.llm.tokens_out} tokens` : ''}{d.llm.cached ? ' · cached' : ''}. The model only interprets text; every value is grounded against the document and every decision is made by code.</p>}
              </Card>
            </div>
          )}
        </div>
      </div>
    </>
  )
}

/* ---------------------------------------------------------------- document + fields side by side */
function FieldsTab({ d }: { d: Detail }) {
  const fields = d.extraction?.fields ?? {}
  const lines = d.extraction?.line_items ?? []
  const viewable = d.document.validation_status === 'accepted'
  return (
    <div className="grid gap-5 xl:grid-cols-2">
      <div className="xl:sticky xl:top-20 xl:self-start">
        {viewable ? <DocumentViewer documentId={d.document.id} page={d.invoice.pages[0]} /> : <Empty title="Original not available" />}
      </div>
      <div className="space-y-5">
        {!d.extraction && <Card><Empty icon={<ScanText className="size-5" />} title="Nothing could be extracted" body="The document was unreadable. Ask the vendor for a legible copy and upload it as a new document." /></Card>}
        {d.extraction && FIELD_GROUPS.map((g) => (
          <Card key={g.title} title={g.title} padded={false}>
            <ul className="divide-y divide-line">
              {g.keys.filter((k) => fields[k]).map((k) => <FieldRow key={k} name={k} fv={fields[k]} />)}
              {!g.keys.some((k) => fields[k]) && <li className="px-5 py-3 text-[13px] text-ink-3">No fields in this group.</li>}
            </ul>
          </Card>
        ))}
        {d.extraction && (
          <Card title={`Line items (${lines.length})`} padded={false}>
            {lines.length === 0 ? <Empty title="No line items extracted" /> : (
              <Table>
                <thead><tr><Th>#</Th><Th>Description</Th><Th>HSN/SAC</Th><Th right>Qty</Th><Th right>Unit price</Th><Th right>Total</Th><Th right>Conf.</Th></tr></thead>
                <tbody>
                  {lines.map((l) => (
                    <tr key={l.line_no} title={l.evidence ?? undefined}>
                      <Td className="text-ink-3 num">{l.line_no}</Td>
                      <Td className="max-w-[260px]">{l.description}{l.discount_raw && <span className="block text-[12px] text-ink-3">discount: {l.discount_raw}</span>}</Td>
                      <Td className="text-ink-2">{l.hsn_sac ?? '—'}</Td>
                      <Td right>{num(l.quantity)} <span className="text-ink-3">{l.uom}</span></Td>
                      <Td right>{inr(l.unit_price)}</Td>
                      <Td right className="font-medium">{inr(l.line_total)}</Td>
                      <Td right><Confidence value={l.confidence} compact /></Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
          </Card>
        )}
        {d.extraction?.warnings && d.extraction.warnings.length > 0 && (
          <Card title="Extraction warnings"><ul className="list-disc space-y-1 pl-5 text-[13px] text-ink-2">{d.extraction.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul></Card>
        )}
      </div>
    </div>
  )
}

function FieldRow({ name, fv }: { name: string; fv: FieldValue }) {
  const [open, setOpen] = useState(false)
  const label = humanize(name).replace('Gstin', 'GSTIN').replace('Po ', 'PO ').replace('Cgst', 'CGST').replace('Sgst', 'SGST').replace('Igst', 'IGST')
  const missing = fv.status !== 'found' || fv.value === null
  return (
    <li>
      <button onClick={() => setOpen(!open)} className="flex w-full items-center gap-3 px-5 py-2.5 text-left hover:bg-surface-2" aria-expanded={open}>
        <span className="w-[34%] shrink-0 text-[13px] text-ink-2">{label}</span>
        <span className={cx('min-w-0 flex-1 truncate text-[13.5px]', missing ? 'italic text-ink-3' : 'font-medium text-ink')}>
          {missing ? (fv.status === 'found' ? 'not stored (below confidence floor)' : humanize(fv.status)) : MONEY.has(name) ? inr(fv.value) : name.endsWith('_date') ? date(fv.value) : fv.value}
        </span>
        {fv.verified_by && <Badge tone="accent" icon={<UserCheck className="size-3" />}>corrected</Badge>}
        <Confidence value={missing ? null : fv.confidence} />
        <ChevronDown className={cx('size-4 shrink-0 text-ink-3 transition', open && 'rotate-180')} />
      </button>
      {open && (
        <div className="space-y-1.5 bg-surface-2 px-5 pb-3 pt-1 text-[12.5px] text-ink-2">
          <p><span className="font-medium text-ink">Source evidence:</span> {fv.evidence ? <code className="rounded bg-surface-3 px-1.5 py-0.5 font-mono text-[12px] text-ink">{fv.evidence}</code> : <span className="text-ink-3">none (value not grounded in the document)</span>}{fv.page ? ` · page ${fv.page}` : ''}</p>
          {fv.raw && fv.raw !== fv.value && <p><span className="font-medium text-ink">As printed:</span> {fv.raw}</p>}
          <p><span className="font-medium text-ink">Method:</span> {fv.method ?? '—'}{fv.verified_by ? ` · verified by ${fv.verified_by}` : ''}</p>
          {Object.keys(fv.confidence_breakdown ?? {}).length > 0 && (
            <p><span className="font-medium text-ink">Confidence = lowest of:</span> {Object.entries(fv.confidence_breakdown).map(([k, v]) => `${k} ${Math.round(v * 100)}%`).join(' · ')}</p>
          )}
          {fv.notes?.map((n, i) => <p key={i} className="text-ink-3">• {n}</p>)}
        </div>
      )}
    </li>
  )
}

/* ---------------------------------------------------------------- checks */
const RESULT_ICON: Record<string, string> = { pass: 'passed', fail: 'failed', warn: 'warning', uncertain: 'warning' }
function ChecksTab({ checks, pipelineOrder }: { checks: Check[]; pipelineOrder: string[] }) {
  const [onlyIssues, setOnlyIssues] = useState(false)
  const shown = onlyIssues ? checks.filter((c) => c.result !== 'pass') : checks
  const stages = [...new Set([...pipelineOrder, ...shown.map((c) => c.stage)])].filter((s) => shown.some((c) => c.stage === s))
  return (
    <Card title={`${checks.length} checks in the latest evidence run`} subtitle="Every check the pipeline recorded — results, expected vs actual, and how findings were resolved"
      actions={<label className="flex items-center gap-2 text-[13px] text-ink-2"><input type="checkbox" checked={onlyIssues} onChange={(e) => setOnlyIssues(e.target.checked)} className="size-4" />Only issues</label>} padded={false}>
      {stages.length === 0 && <Empty icon={<CheckCircle2 className="size-5" />} title="No issues" />}
      {stages.map((s) => (
        <div key={s} className="border-b border-line last:border-0">
          <p className="bg-surface-2 px-5 py-2 text-[12px] font-semibold uppercase tracking-wide text-ink-3">{humanize(s)}</p>
          <ul className="divide-y divide-line">
            {shown.filter((c) => c.stage === s).map((c) => (
              <li key={c.id} className="flex gap-3 px-5 py-2.5">
                <StageIcon status={c.resolved_by ? 'passed' : RESULT_ICON[c.result] ?? 'pending'} className="mt-0.5" />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[13px] font-medium text-ink">{humanize(c.check)}</span>
                    {c.finding && <CodeChip code={c.finding} />}
                    {c.resolved_by && <Badge tone="good" icon={c.resolved_by.startsWith('memory') ? <BrainCircuit className="size-3" /> : <UserCheck className="size-3" />}>resolved by {resolvedLabel(c.resolved_by)}</Badge>}
                  </div>
                  <p className="mt-0.5 break-words text-[13px] text-ink-2">{c.message}</p>
                  {(c.expected !== null || c.actual !== null) && <p className="mt-0.5 break-words text-[12px] text-ink-3">expected <span className="font-mono text-ink-2">{show(c.expected)}</span> · actual <span className="font-mono text-ink-2">{show(c.actual)}</span></p>}
                </div>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </Card>
  )
}

/* ---------------------------------------------------------------- duplicates & memory */
function DuplicatesTab({ d }: { d: Detail }) {
  const mem = useQuery({ queryKey: ['memory-lookup', d.invoice.id], queryFn: () => api.get<{ lookups: { result: string; message: string; applied: boolean | null; memory_label: string | null; candidates: { label?: string; reasons?: string[]; eligible?: boolean }[] }[] }>(`/invoices/${d.invoice.id}/memory`) })
  return (
    <div className="grid gap-5 lg:grid-cols-2">
      <Card title={<span className="flex items-center gap-2"><Copy className="size-4" />Duplicate detection</span>} subtitle="Multi-signal comparison against earlier invoices (OCR-normalised numbers, amounts, dates, vendor)">
        {d.duplicates.length === 0 ? <p className="text-[13.5px] text-ink-2"><ShieldCheck className="mr-1.5 inline size-4 text-good" />No earlier invoice matched.</p> : (
          <ul className="space-y-3">
            {d.duplicates.map((m) => (
              <li key={m.matched_invoice_id} className="rounded-lg border border-line p-3">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={m.classification === 'confirmed' ? 'bad' : 'warn'}>{m.classification} duplicate</Badge>
                  <Link to={`/invoices/${m.matched_invoice_id}`} className="font-medium text-accent-ink hover:underline">{m.matched_public_id}</Link>
                  <span className="text-[12px] text-ink-3 num">score {m.score}</span>
                </div>
                <ul className="mt-2 grid gap-x-4 gap-y-0.5 text-[12.5px] text-ink-2 sm:grid-cols-2">
                  {Object.entries(m.signals).map(([k, v]) => <li key={k}><span className="text-ink-3">{humanize(k)}:</span> {show(v)}</li>)}
                </ul>
              </li>
            ))}
          </ul>
        )}
      </Card>
      <Card title={<span className="flex items-center gap-2"><BrainCircuit className="size-4" />Exception-memory lookup</span>} subtitle="Past human resolutions considered for this invoice, and why each was or wasn't applied">
        {mem.isLoading && <Loading />}
        {mem.error && <ErrorState error={mem.error} />}
        {mem.data && mem.data.lookups.length === 0 && <p className="text-[13.5px] text-ink-2">No memory-eligible discrepancy on this invoice, so no lookup was needed.</p>}
        {mem.data?.lookups.map((l, i) => (
          <div key={i} className="mb-3 rounded-lg border border-line p-3 last:mb-0">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={l.applied ? 'good' : l.result === 'pass' ? 'good' : 'warn'}>{l.applied ? `applied ${l.memory_label}` : 'not applied'}</Badge>
            </div>
            <p className="mt-1.5 text-[13px] text-ink-2">{l.message}</p>
            {l.candidates?.length > 0 && (
              <ul className="mt-2 space-y-1 text-[12.5px]">
                {l.candidates.map((c, k) => (
                  <li key={k} className="flex gap-2"><span className="font-medium text-ink">{c.label ?? `candidate ${k + 1}`}</span><span className="text-ink-2">{c.eligible ? 'eligible' : (c.reasons ?? []).join('; ')}</span></li>
                ))}
              </ul>
            )}
          </div>
        ))}
      </Card>
    </div>
  )
}

/* ---------------------------------------------------------------- reviews & drafts */
function ReviewTab({ history, historyLoading, drafts, draftsLoading }: { history?: HumanReviewRow[]; historyLoading: boolean; drafts: Communication[]; draftsLoading: boolean }) {
  return (
    <div className="grid gap-5 lg:grid-cols-2">
      <Card title={<span className="flex items-center gap-2"><History className="size-4" />Reviewer actions</span>} subtitle="Append-only: the system's status and findings at the time, and the reviewer's outcome">
        {historyLoading && <Loading />}
        {history && history.length === 0 && <p className="text-[13.5px] text-ink-3">No reviewer has acted on this invoice yet.</p>}
        <ol className="space-y-3">
          {history?.map((h) => (
            <li key={h.id} className="rounded-lg border border-line p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[13.5px] font-medium text-ink">{humanize(h.action)} · {h.reviewer}</span>
                <span className="text-[12px] text-ink-3">{dateTime(h.at)}</span>
              </div>
              {h.reason && <p className="mt-1 text-[13px] text-ink-2">“{h.reason}”</p>}
              <p className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[12px] text-ink-3">
                system said {h.system_status}{h.system_codes.length > 0 && ':'} {h.system_codes.map((c) => <CodeChip key={c} code={c} />)}
                {h.final_status && <>→ <StatusBadge status={h.final_status} /></>}
              </p>
              {h.field_corrections.length > 0 && (
                <ul className="mt-2 space-y-0.5 text-[12.5px] text-ink-2">
                  {h.field_corrections.map((f, i) => <li key={i}>{f.label}: <span className="text-ink-3 line-through">{String(f.before ?? '—')}</span> → <span className="font-medium text-ink">{String(f.after)}</span></li>)}
                </ul>
              )}
            </li>
          ))}
        </ol>
      </Card>
      <div className="space-y-4">
        {draftsLoading && <Card><Loading /></Card>}
        {!draftsLoading && drafts.length === 0 && <Card><Empty icon={<Mail className="size-5" />} title="No vendor emails" body="A draft is prepared only when the vendor has to act, or when an invoice is rejected." /></Card>}
        {drafts.map((c) => <DraftCard key={c.id} draft={c} />)}
      </div>
    </div>
  )
}

/* ---------------------------------------------------------------- audit */
function AuditTab({ id }: { id: number }) {
  const q = useQuery({ queryKey: ['invoice-audit', id], queryFn: () => api.get<AuditEntry[]>(`/audit/${id}`) })
  if (q.isLoading) return <Card><Loading rows={8} /></Card>
  if (q.error) return <ErrorState error={q.error} />
  return (
    <Card title={`${q.data!.length} audit events`} subtitle="Upload, quality, OCR, every stage, decisions and human actions — in order" padded={false}>
      <ol className="divide-y divide-line">
        {q.data!.map((e) => (
          <li key={e.id} className="flex gap-4 px-5 py-2.5 text-[13px]">
            <span className="w-[150px] shrink-0 text-[12px] text-ink-3 num">{dateTime(e.created_at)}</span>
            <span className="w-[170px] shrink-0"><Badge tone={/fail|error|denied|reject/.test(e.event_type) ? 'bad' : /decision|status/.test(e.event_type) ? 'accent' : 'neutral'}>{e.event_type}</Badge></span>
            <span className="min-w-0 flex-1 break-words text-ink-2">{e.message}</span>
            <span className="hidden w-[90px] shrink-0 text-right text-[12px] text-ink-3 sm:block"><FileSearch className="mr-1 inline size-3" />{e.actor}</span>
          </li>
        ))}
      </ol>
    </Card>
  )
}

/* ---------------------------------------------------------------- the route this invoice took through the LangGraph graph */
function GraphRoute({ id }: { id: number }) {
  const q = useQuery({ queryKey: ['invoice-audit', id], queryFn: () => api.get<AuditEntry[]>(`/audit/${id}`) })
  const ev = [...(q.data ?? [])].reverse().find((e) => e.event_type === 'graph_route')
  const route = (ev?.data?.route as string[] | undefined) ?? []
  if (!route.length) return null
  return (
    <div className="mb-4 rounded-lg border border-line bg-surface-2 px-3.5 py-2.5">
      <p className="mb-1.5 text-[12px] font-semibold uppercase tracking-wide text-ink-3">Route taken through the graph</p>
      <p className="flex flex-wrap items-center gap-1 text-[12.5px] text-ink-2">
        {route.map((n, i) => (
          <span key={i} className="inline-flex items-center gap-1">
            <span className={n === 'finalise_stopped' ? 'font-semibold text-warn-ink' : 'text-ink'}>{n === 'finalise_stopped' ? 'finalise early stop' : humanize(n)}</span>
            {i < route.length - 1 && <span className="text-ink-3">→</span>}
          </span>
        ))}
      </p>
    </div>
  )
}
