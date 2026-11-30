import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { ChevronDown, ChevronLeft, ChevronRight, Download, FileSpreadsheet, ScrollText, Search } from 'lucide-react'
import { Fragment, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Badge, Button, Card, Empty, ErrorState, Input, Loading, PageHeader, Table, Tabs, Td, Th, cx, useToast } from '../components/ui'
import { api } from '../lib/api'
import { toCsv } from '../lib/csv'
import { dateTime } from '../lib/format'
import type { AuditEntry, InvoiceListItem, Metrics, Page, PaymentQueue } from '../lib/types'

const PAGE = 50
type View = 'audit' | 'reports'

export default function Audit() {
  const [view, setView] = useState<View>('audit')
  return (
    <>
      <PageHeader title="Audit trail & reports" subtitle="Every operation — uploads, stages, decisions, reviewer actions, configuration changes — is recorded append-only. Reports export the stored data as-is." />
      <div className="mb-5"><Tabs<View> value={view} onChange={setView} tabs={[{ key: 'audit', label: 'Audit trail' }, { key: 'reports', label: 'Reports & exports' }]} /></div>
      {view === 'audit' ? <AuditLog /> : <Reports />}
    </>
  )
}

function AuditLog() {
  const [type, setType] = useState('')
  const [typed, setTyped] = useState('')
  const [offset, setOffset] = useState(0)
  const [openId, setOpenId] = useState<number | null>(null)
  useEffect(() => { const t = setTimeout(() => { setType(typed.trim()); setOffset(0) }, 350); return () => clearTimeout(t) }, [typed])
  const qs = new URLSearchParams({ limit: String(PAGE), offset: String(offset) })
  if (type) qs.set('event_type', type)
  const q = useQuery({ queryKey: ['audit', qs.toString()], queryFn: () => api.get<Page<AuditEntry>>(`/audit?${qs}`), placeholderData: keepPreviousData, refetchInterval: 10000 })
  return (
    <Card padded={false}>
      <div className="flex flex-wrap items-center gap-2.5 border-b border-line px-5 py-3">
        <div className="relative min-w-[240px] flex-1 sm:max-w-sm">
          <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-ink-3" />
          <Input className="pl-9" placeholder="Event type, e.g. decision_made, review_denied" value={typed} onChange={(e) => setTyped(e.target.value)} list="audit-types" />
          <datalist id="audit-types">
            {['decision_made', 'status_changed', 'stage_completed', 'invoice_extracted', 'memory_applied', 'memory_revoked', 'review_denied', 'fields_corrected', 'information_requested', 'communication_approved', 'duplicate_cleared', 'invoice_effects_released', 'config_changed', 'document_rejected', 'job_failed'].map((t) => <option key={t} value={t} />)}
          </datalist>
        </div>
        <span className="ml-auto text-[12.5px] text-ink-3 num">{q.data ? `${q.data.total} event(s)` : ''}</span>
      </div>
      {q.isLoading && <div className="p-5"><Loading rows={8} /></div>}
      {q.error && <div className="p-5"><ErrorState error={q.error} onRetry={() => q.refetch()} /></div>}
      {q.data && q.data.items.length === 0 && <Empty icon={<ScrollText className="size-5" />} title="No events" />}
      {q.data && q.data.items.length > 0 && (
        <div className={cx(q.isPlaceholderData && 'opacity-60')}>
          <Table>
            <thead><tr><Th>Time</Th><Th>Event</Th><Th>Actor</Th><Th>What happened</Th><Th>Refs</Th><Th /></tr></thead>
            <tbody>
              {q.data.items.map((e) => (
                <Fragment key={e.id}>
                  <tr className="cursor-pointer hover:bg-surface-2" onClick={() => setOpenId(openId === e.id ? null : e.id)}>
                    <Td className="whitespace-nowrap text-[12.5px] text-ink-2 num">{dateTime(e.created_at)}</Td>
                    <Td><Badge tone={/fail|error|denied|reject/.test(e.event_type) ? 'bad' : /decision|status|approved/.test(e.event_type) ? 'accent' : /revok/.test(e.event_type) ? 'hold' : 'neutral'}>{e.event_type}</Badge>{e.stage && <p className="mt-0.5 text-[11.5px] text-ink-3">{e.stage}</p>}</Td>
                    <Td className="whitespace-nowrap text-ink-2">{e.actor}</Td>
                    <Td className="max-w-[560px] break-words text-[13px]">{e.message}</Td>
                    <Td className="whitespace-nowrap text-[12px]">
                      {e.invoice_id && <Link to={`/invoices/${e.invoice_id}`} className="text-accent-ink hover:underline" onClick={(ev) => ev.stopPropagation()}>invoice #{e.invoice_id}</Link>}
                      {e.job_id && <Link to={`/runs/${e.job_id}`} className="ml-2 text-accent-ink hover:underline" onClick={(ev) => ev.stopPropagation()}>run</Link>}
                    </Td>
                    <Td>{e.data && <ChevronDown className={cx('size-4 text-ink-3 transition', openId === e.id && 'rotate-180')} />}</Td>
                  </tr>
                  {openId === e.id && e.data && (
                    <tr><td colSpan={6} className="border-b border-line bg-surface-2 px-5 py-3"><pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words font-mono text-[12px] text-ink-2 scroll-thin">{JSON.stringify(e.data, null, 2)}</pre></td></tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </Table>
          <div className="flex items-center justify-between px-5 py-3 text-[12.5px] text-ink-3">
            <span className="num">{offset + 1}–{Math.min(offset + PAGE, q.data.total)} of {q.data.total}</span>
            <div className="flex gap-2">
              <Button size="sm" disabled={offset === 0} icon={<ChevronLeft className="size-3.5" />} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Newer</Button>
              <Button size="sm" disabled={offset + PAGE >= q.data.total} onClick={() => setOffset(offset + PAGE)}>Older<ChevronRight className="size-3.5" /></Button>
            </div>
          </div>
        </div>
      )}
    </Card>
  )
}

/* ---------------------------------------------------------------- reports: exports of stored data, no recomputation */
function today() { return new Date().toISOString().slice(0, 10) }
function download(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/csv;charset=utf-8' }))
  const a = document.createElement('a')
  a.href = url; a.download = name; a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function Reports() {
  const toast = useToast()
  const metrics = useQuery({ queryKey: ['metrics'], queryFn: () => api.get<Metrics>('/dashboard/metrics') })
  const [busy, setBusy] = useState<string | null>(null)
  const run = async (key: string, fn: () => Promise<void>) => {
    setBusy(key)
    try { await fn() } catch (e) { toast({ tone: 'bad', title: 'Export failed', body: e instanceof Error ? e.message : String(e) }) } finally { setBusy(null) }
  }
  const reports = [
    { key: 'register', title: 'Invoice register', body: 'Every invoice with status, amounts, PO, open findings and reviewer.', fn: async () => {
      const r = await api.get<Page<InvoiceListItem>>('/invoices?limit=500')
      download(`invoice-register-${today()}.csv`, toCsv(r.items.map((i) => ({ public_id: i.public_id, invoice_number: i.invoice_number, vendor: i.vendor_name_extracted, invoice_date: i.invoice_date, po_number: i.po_number, currency: i.currency, grand_total: i.grand_total, status: i.status, open_findings: i.decision_codes, assigned_reviewer: i.assigned_reviewer, created_at: i.created_at }))))
    } },
    { key: 'payments', title: 'Payment hand-off list', body: 'Approved invoices by due date, with payment holds flagged.', fn: async () => {
      const r = await api.get<PaymentQueue>('/payments/queue')
      download(`payment-queue-${today()}.csv`, toCsv(r.items.map((i) => ({ due_date: i.due_date, public_id: i.public_id, invoice_number: i.invoice_number, vendor: i.vendor, grand_total: i.grand_total, payment_hold: i.hold ? 'YES' : '', hold_reason: i.hold_reason, approved_by: i.approved_by, approved_at: i.approved_at }))))
    } },
    { key: 'audit', title: 'Audit trail (latest 1,000 events)', body: 'Time, event, actor, message and references.', fn: async () => {
      const r = await api.get<Page<AuditEntry>>('/audit?limit=1000')
      download(`audit-trail-${today()}.csv`, toCsv(r.items.map((e) => ({ at: e.created_at, event: e.event_type, stage: e.stage, actor: e.actor, message: e.message, invoice_id: e.invoice_id, document_id: e.document_id, job_id: e.job_id }))))
    } },
  ]
  return (
    <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <Card title="Exports" subtitle="CSV, generated from the API's stored values">
        <ul className="divide-y divide-line">
          {reports.map((r) => (
            <li key={r.key} className="flex items-center gap-3 py-3 first:pt-0 last:pb-0">
              <FileSpreadsheet className="size-5 shrink-0 text-ink-3" />
              <div className="min-w-0 flex-1"><p className="text-[13.5px] font-medium text-ink">{r.title}</p><p className="text-[12.5px] text-ink-3">{r.body}</p></div>
              <Button size="sm" icon={<Download className="size-3.5" />} loading={busy === r.key} onClick={() => run(r.key, r.fn)}>CSV</Button>
            </li>
          ))}
        </ul>
      </Card>
      <Card title="Exception summary" subtitle="Open findings across current invoices" padded={false}>
        {metrics.isLoading && <div className="p-5"><Loading /></div>}
        {metrics.data && (
          <Table>
            <thead><tr><Th>Finding</Th><Th right>Invoices</Th></tr></thead>
            <tbody>
              {metrics.data.top_findings.map((f) => <tr key={f.code}><Td><Link to={`/invoices?exception=${f.code}`} className="text-accent-ink hover:underline">{f.code}</Link></Td><Td right>{f.count}</Td></tr>)}
              {!metrics.data.top_findings.length && <tr><Td className="text-ink-3">No open findings.</Td><Td /></tr>}
            </tbody>
          </Table>
        )}
      </Card>
    </div>
  )
}
