import { Link } from 'react-router-dom'
import { duration } from '../lib/format'
import type { SnapshotInvoice, StageState, StageStatus } from '../lib/types'
import { StageIcon, StatusBadge, cx } from './ui'

export const DOC_STAGES = ['ingest', 'quality', 'text_extraction', 'structuring']
const TERMINAL: StageStatus[] = ['passed', 'warning', 'failed', 'skipped']
export const isTerminal = (s: string) => (TERMINAL as string[]).includes(s)

/** What a stage shows at the current replay position (stages beyond the cursor are not revealed yet). */
export function revealed(status: StageStatus, index: number, cursor: number | null): StageStatus {
  if (cursor === null || index < cursor) return status
  if (index === cursor) return status === 'pending' ? 'pending' : 'running'
  return 'pending'
}

const ROW_TONE: Record<string, string> = {
  passed: 'border-good/25', warning: 'border-warn/40', failed: 'border-bad/35', running: 'border-accent/50 bg-accent-soft/40',
  skipped: 'border-line', pending: 'border-line',
}

export function StageTimeline({ stages, invoices = [], cursor = null, compact }: {
  stages: StageState[]; invoices?: SnapshotInvoice[]; cursor?: number | null; compact?: boolean
}) {
  const multi = invoices.length > 1
  return (
    <ol className="relative space-y-2">
      {stages.map((s, i) => {
        const st = revealed(s.status, i, cursor)
        const perInvoice = multi && !DOC_STAGES.includes(s.key)
        return (
          <li key={s.key} className={cx('animate-enter rounded-lg border bg-surface px-3.5 py-2.5 transition-colors', ROW_TONE[st] ?? 'border-line')}>
            <div className="flex items-start gap-3">
              <div className="mt-px flex flex-col items-center">
                <StageIcon status={st} />
              </div>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                  <p className={cx('text-[13.5px] font-medium', st === 'pending' ? 'text-ink-3' : 'text-ink')}>
                    <span className="mr-1.5 text-[12px] text-ink-3 num">{String(i + 1).padStart(2, '0')}</span>{s.label}
                  </p>
                  {st !== 'pending' && st !== 'running' && s.duration_ms !== null && s.duration_ms !== undefined && (
                    <span className="text-[12px] text-ink-3 num">{duration(s.duration_ms)}</span>
                  )}
                  {st === 'running' && <span className="text-[12px] font-medium text-accent-ink">running…</span>}
                </div>
                {!perInvoice && s.summary && st !== 'pending' && st !== 'running' && !compact && (
                  <p className="mt-0.5 break-words text-[12.5px] leading-relaxed text-ink-2">{s.summary}</p>
                )}
                {perInvoice && st !== 'pending' && (
                  <ul className="mt-1.5 space-y-1">
                    {invoices.map((inv, n) => {
                      const p = inv.pipeline.find((x) => x.key === s.key)
                      const pst = revealed((p?.status ?? 'pending') as StageStatus, i, cursor)
                      return (
                        <li key={inv.id} className="flex items-start gap-2 text-[12.5px]">
                          <StageIcon status={pst} className="!size-[15px] mt-px" />
                          <span className="shrink-0 font-medium text-ink-2">Invoice {n + 1}</span>
                          <span className="min-w-0 break-words text-ink-2">{pst === 'running' ? 'running…' : pst === 'pending' ? 'waiting' : p?.summary}</span>
                        </li>
                      )
                    })}
                  </ul>
                )}
              </div>
            </div>
          </li>
        )
      })}
    </ol>
  )
}

/** Per-invoice progress strip for a multi-invoice document. */
export function InvoiceProgress({ invoices, cursor, stageKeys }: { invoices: SnapshotInvoice[]; cursor: number | null; stageKeys: string[] }) {
  return (
    <div className="grid gap-3 md:grid-cols-2">
      {invoices.map((inv, n) => {
        const done = inv.pipeline.filter((p) => isTerminal(p.status) && (cursor === null || stageKeys.indexOf(p.key) < cursor)).length
        const total = inv.pipeline.length || 1
        const finished = done >= total
        return (
          <div key={inv.id} className="rounded-lg border border-line bg-surface-2 px-4 py-3">
            <div className="flex items-center justify-between gap-2">
              <p className="text-[13px] font-medium text-ink">Invoice {n + 1}{inv.invoice_number ? ` · ${inv.invoice_number}` : ''}</p>
              {finished ? <StatusBadge status={inv.status} /> : <span className="text-[12px] text-accent-ink num">{done}/{total} stages</span>}
            </div>
            <div className="mt-2 flex gap-[2px]" aria-label={`${done} of ${total} stages complete`}>
              {inv.pipeline.map((p) => {
                const st = revealed(p.status, stageKeys.indexOf(p.key), cursor)
                const bg = st === 'passed' ? 'bg-good' : st === 'warning' ? 'bg-warn' : st === 'failed' ? 'bg-bad' : st === 'running' ? 'bg-accent animate-soft-pulse' : st === 'skipped' ? 'bg-line-strong' : 'bg-surface-3'
                return <span key={p.key} title={`${p.label}: ${st}`} className={cx('h-1.5 flex-1 rounded-full', bg)} />
              })}
            </div>
            <Link to={`/invoices/${inv.id}`} className="mt-2 inline-block text-[12px] font-medium text-accent-ink hover:underline">{inv.public_id} →</Link>
          </div>
        )
      })}
    </div>
  )
}
