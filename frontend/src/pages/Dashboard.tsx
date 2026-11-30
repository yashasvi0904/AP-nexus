import { useQuery } from '@tanstack/react-query'
import {
  Ban, BrainCircuit, CheckCircle2, Clock, Copy, FileStack, Gauge, PauseCircle, ScanText, Timer, UploadCloud, XCircle,
} from 'lucide-react'
import { Link, useNavigate } from 'react-router-dom'
import { BarList, StageMatrix, StatTile, StatusDistribution } from '../components/charts'
import { Button, Card, Empty, ErrorState, JobBadge, Loading, PageHeader, StatusBadge, Table, Td, Th, ruleOf, useRules } from '../components/ui'
import { api } from '../lib/api'
import { ago, duration, inr, inrCompact, pct } from '../lib/format'
import type { Metrics, RunItem } from '../lib/types'

export default function Dashboard() {
  const nav = useNavigate()
  const m = useQuery({ queryKey: ['metrics'], queryFn: () => api.get<Metrics>('/dashboard/metrics'), refetchInterval: 15000 })
  const runs = useQuery({ queryKey: ['runs', 6], queryFn: () => api.get<{ items: RunItem[] }>('/jobs?limit=6'), refetchInterval: 10000 })
  const rules = useRules()

  return (
    <>
      <PageHeader
        title="Accounts payable overview"
        subtitle="Live from the AP Nexus database — every figure below is a count or sum of stored invoices, checks and decisions."
        actions={<Button variant="primary" icon={<UploadCloud className="size-4" />} onClick={() => nav('/process')}>Process invoices</Button>}
      />
      {m.isLoading && <Card><Loading rows={4} /></Card>}
      {m.error && <ErrorState error={m.error} onRetry={() => m.refetch()} />}
      {m.data && m.data.invoices_total === 0 && (
        <Card><Empty icon={<FileStack className="size-6" />} title="No invoices processed yet"
          body="Upload an invoice or run one of the demo samples — the dashboard fills in from the real pipeline results."
          action={<Button variant="primary" onClick={() => nav('/process')}>Go to upload</Button>} /></Card>
      )}
      {m.data && m.data.invoices_total > 0 && (
        <div className="space-y-5">
          <div className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-5">
            <StatTile label="Invoices processed" value={m.data.invoices_total} sub={`${inrCompact(m.data.total_invoice_value)} total value`} icon={<FileStack className="size-4" />} onClick={() => nav('/invoices')} />
            <StatTile tone="good" label="Approved" value={m.data.approved} sub={`${inrCompact(m.data.amount_approved)} in payment queue`} icon={<CheckCircle2 className="size-4 text-good" />} onClick={() => nav('/invoices?status=APPROVED')} />
            <StatTile tone="warn" label="Pending review" value={m.data.pending} sub={`${inrCompact(m.data.amount_awaiting_approval)} awaiting decision`} icon={<Clock className="size-4 text-warn" />} onClick={() => nav('/invoices?status=PENDING')} />
            <StatTile tone="bad" label="Rejected" value={m.data.rejected} sub={`${inrCompact(m.data.value_by_status?.REJECTED)} not payable`} icon={<XCircle className="size-4 text-bad" />} onClick={() => nav('/invoices?status=REJECTED')} />
            <StatTile tone="hold" label="Payment holds" value={m.data.payment_holds} sub="approved, basis revoked later" icon={<PauseCircle className="size-4 text-hold" />} onClick={() => nav('/payments')}
              title="Approved invoices whose exception-memory record was revoked after approval — not to be paid without a second look" />
          </div>

          <div className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-6">
            <MiniStat icon={<ScanText className="size-4" />} label="Extraction success" value={pct(m.data.extraction_success_rate)} hint="invoices that passed the completeness gate" />
            <MiniStat icon={<Timer className="size-4" />} label="Avg. processing time" value={duration(m.data.avg_processing_ms)} hint="upload → decision" />
            <MiniStat icon={<Copy className="size-4" />} label="Duplicates caught" value={`${m.data.duplicates_detected.confirmed} + ${m.data.duplicates_detected.probable}`} hint="confirmed + probable" />
            <MiniStat icon={<Ban className="size-4" />} label="Uploads rejected" value={m.data.uploads_rejected} hint="encrypted, corrupt, wrong file, not an invoice" />
            <MiniStat icon={<BrainCircuit className="size-4" />} label="Memory applications" value={m.data.memory_applications} hint="past human resolutions reused" />
            <MiniStat icon={<Gauge className="size-4" />} label="Review backlog" value={m.data.review_backlog} hint={m.data.processing_errors ? `${m.data.processing_errors} processing error(s)` : 'open review tasks'} warn={m.data.processing_errors > 0} />
          </div>

          <div className="grid gap-5 xl:grid-cols-5">
            <Card className="xl:col-span-3" title="Decision outcomes" subtitle="Invoice count and value by status">
              <StatusDistribution counts={m.data.by_status} values={m.data.value_by_status} format={(v) => inr(v)} />
            </Card>
            <Card className="xl:col-span-2" title="Most frequent findings" subtitle="Open reasons across current invoices">
              <BarList valueLabel="Invoices with this finding"
                onSelect={(code) => nav(`/invoices?exception=${code}`)}
                rows={m.data.top_findings.map((f) => {
                  const r = ruleOf(rules.data, f.code)
                  return { key: f.code, label: r.label, value: f.count, detail: <>{f.code} · {r.category}<br />{r.actions.join('; ')}</> }
                })} />
            </Card>
          </div>

          <div className="grid gap-5 xl:grid-cols-5">
            <Card className="xl:col-span-3" title="Pipeline stage outcomes" subtitle="Per invoice, what each stage concluded">
              <StageMatrix rows={m.data.stage_outcomes} />
            </Card>
            <Card className="xl:col-span-2" title="Vendors by exceptions" subtitle="Invoices with at least one open finding" padded={false}>
              <Table>
                <thead><tr><Th>Vendor</Th><Th right>Invoices</Th><Th right>With exceptions</Th><Th right>Value</Th></tr></thead>
                <tbody>
                  {m.data.vendor_exceptions.map((v) => (
                    <tr key={v.vendor} className="hover:bg-surface-2">
                      <Td className="max-w-[200px] truncate">{v.vendor}</Td>
                      <Td right>{v.invoices}</Td>
                      <Td right><span className={v.with_exceptions ? 'font-semibold text-warn-ink' : 'text-ink-3'}>{v.with_exceptions}</span>{v.rejected ? <span className="ml-1 text-[12px] text-bad-ink">({v.rejected} rej.)</span> : null}</Td>
                      <Td right>{inrCompact(v.value)}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            </Card>
          </div>
        </div>
      )}

      <Card className="mt-5" title="Recent processing runs" actions={<Link to="/runs" className="text-[13px] font-medium text-accent-ink hover:underline">View all</Link>} padded={false}>
        {runs.isLoading && <div className="p-5"><Loading /></div>}
        {runs.error && <div className="p-5"><ErrorState error={runs.error} /></div>}
        {runs.data && runs.data.items.length === 0 && <Empty title="No runs yet" />}
        {runs.data && runs.data.items.length > 0 && (
          <Table>
            <thead><tr><Th>Document</Th><Th>Run</Th><Th>Outcome</Th><Th right>Duration</Th><Th right>Started</Th></tr></thead>
            <tbody>
              {runs.data.items.map((r) => (
                <tr key={r.id} className="cursor-pointer hover:bg-surface-2" onClick={() => nav(`/runs/${r.id}`)}>
                  <Td className="max-w-[280px] truncate font-medium">{r.document?.filename}</Td>
                  <Td><JobBadge status={r.status} /></Td>
                  <Td>
                    <div className="flex flex-wrap gap-1.5">
                      {r.invoices.map((i) => <StatusBadge key={i.id} status={i.status} />)}
                      {!r.invoices.length && r.document?.validation_status === 'rejected' && <span className="text-[12.5px] text-bad-ink">{r.document.validation_reason}</span>}
                    </div>
                  </Td>
                  <Td right>{duration(r.duration_ms)}</Td>
                  <Td right className="text-ink-2">{ago(r.created_at)}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
    </>
  )
}

function MiniStat({ icon, label, value, hint, warn }: { icon: React.ReactNode; label: string; value: React.ReactNode; hint: string; warn?: boolean }) {
  return (
    <div className="rounded-xl border border-line bg-surface px-4 py-3" title={hint}>
      <p className="flex items-center gap-1.5 text-[12px] text-ink-3">{icon}{label}</p>
      <p className="mt-1 text-[18px] font-semibold text-ink num">{value}</p>
      <p className={warn ? 'text-[11.5px] font-medium text-serious-ink' : 'text-[11.5px] text-ink-3'}>{hint}</p>
    </div>
  )
}
