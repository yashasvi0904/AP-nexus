/* Small, dependency-free charts. Rules followed: one value axis, thin marks with 4px rounded data ends,
   2px surface gaps between segments, status colours only for status (always with icon + label),
   text in ink tokens (never the series colour), a hover tooltip on every mark, numbers available as text. */
import { AlertTriangle, CheckCircle2, CircleSlash, Clock, Loader2, XCircle } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { cx } from './ui'

export function StatTile({ label, value, sub, icon, tone = 'neutral', onClick, title }: {
  label: string; value: ReactNode; sub?: ReactNode; icon?: ReactNode; tone?: 'neutral' | 'good' | 'warn' | 'bad' | 'hold' | 'accent'
  onClick?: () => void; title?: string
}) {
  const ring = { neutral: '', good: 'before:bg-good', warn: 'before:bg-warn', bad: 'before:bg-bad', hold: 'before:bg-hold', accent: 'before:bg-accent' }[tone]
  const Comp = onClick ? 'button' : 'div'
  return (
    <Comp onClick={onClick} title={title}
      className={cx('relative overflow-hidden rounded-xl border border-line bg-surface px-5 py-4 text-left shadow-[0_1px_2px_rgba(16,24,40,.04)]',
        tone !== 'neutral' && 'before:absolute before:inset-y-0 before:left-0 before:w-1', ring,
        onClick && 'transition hover:border-line-strong hover:shadow-md')}>
      <div className="flex items-start justify-between gap-2">
        <p className="text-[12.5px] font-medium text-ink-2">{label}</p>
        {icon && <span className="text-ink-3">{icon}</span>}
      </div>
      <p className="mt-1.5 text-[26px] font-semibold leading-tight tracking-tight text-ink num">{value}</p>
      {sub && <p className="mt-1 text-[12.5px] text-ink-3 num">{sub}</p>}
    </Comp>
  )
}

/* ---------------------------------------------------------------- status distribution (segmented bar) */
const STATUS_SEG: Record<string, { label: string; color: string; Icon: typeof CheckCircle2 }> = {
  APPROVED: { label: 'Approved', color: 'var(--good)', Icon: CheckCircle2 },
  PENDING: { label: 'Pending review', color: 'var(--warn)', Icon: Clock },
  REJECTED: { label: 'Rejected', color: 'var(--bad)', Icon: XCircle },
  PROCESSING: { label: 'Processing', color: 'var(--accent)', Icon: Loader2 },
}

export function StatusDistribution({ counts, values, format }: { counts: Record<string, number>; values?: Record<string, string>; format: (v: string) => string }) {
  const order = ['APPROVED', 'PENDING', 'REJECTED', 'PROCESSING'].filter((k) => (counts[k] ?? 0) > 0)
  const total = order.reduce((s, k) => s + (counts[k] ?? 0), 0)
  const [hover, setHover] = useState<string | null>(null)
  if (!total) return <p className="text-[13px] text-ink-3">No invoices yet.</p>
  return (
    <div>
      <div className="relative flex h-3.5 w-full gap-[2px] overflow-visible" role="img"
        aria-label={order.map((k) => `${STATUS_SEG[k].label}: ${counts[k]}`).join(', ')}>
        {order.map((k, i) => (
          <div key={k} onMouseEnter={() => setHover(k)} onMouseLeave={() => setHover(null)}
            className={cx('relative h-full cursor-default transition-opacity', hover && hover !== k && 'opacity-40',
              i === 0 && 'rounded-l', i === order.length - 1 && 'rounded-r')}
            style={{ width: `${(counts[k] / total) * 100}%`, background: STATUS_SEG[k].color, minWidth: 6 }}>
            {hover === k && (
              <div className="pointer-events-none absolute bottom-full left-1/2 z-10 mb-2 -translate-x-1/2 whitespace-nowrap rounded-md border border-line bg-surface px-2.5 py-1.5 text-[12px] shadow-lg">
                <span className="font-medium text-ink">{STATUS_SEG[k].label}</span>
                <span className="ml-2 text-ink-2 num">{counts[k]} · {Math.round((counts[k] / total) * 100)}%</span>
                {values?.[k] && <span className="block text-ink-3 num">{format(values[k])}</span>}
              </div>
            )}
          </div>
        ))}
      </div>
      <ul className="mt-4 grid grid-cols-2 gap-x-4 gap-y-2.5 sm:grid-cols-4">
        {['APPROVED', 'PENDING', 'REJECTED', 'PROCESSING'].map((k) => {
          const s = STATUS_SEG[k]
          return (
            <li key={k} className="flex items-start gap-2" onMouseEnter={() => setHover(k)} onMouseLeave={() => setHover(null)}>
              <s.Icon className="mt-0.5 size-4 shrink-0" style={{ color: s.color }} />
              <div className="min-w-0">
                <p className="text-[12.5px] text-ink-2">{s.label}</p>
                <p className="text-[15px] font-semibold text-ink num">{counts[k] ?? 0}</p>
                {values && <p className="text-[12px] text-ink-3 num">{format(values[k] ?? '0')}</p>}
              </div>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

/* ---------------------------------------------------------------- ranked horizontal bars (single series) */
export function BarList({ rows, valueLabel, onSelect }: {
  rows: { key: string; label: ReactNode; value: number; detail?: ReactNode }[]; valueLabel: string; onSelect?: (key: string) => void
}) {
  const max = Math.max(1, ...rows.map((r) => r.value))
  const [hover, setHover] = useState<string | null>(null)
  if (!rows.length) return <p className="text-[13px] text-ink-3">Nothing to show yet.</p>
  return (
    <ul className="space-y-2.5" aria-label={valueLabel}>
      {rows.map((r) => (
        <li key={r.key} onMouseEnter={() => setHover(r.key)} onMouseLeave={() => setHover(null)}
          onClick={onSelect ? () => onSelect(r.key) : undefined}
          className={cx('relative', onSelect && 'cursor-pointer')}>
          <div className="mb-1 flex items-baseline justify-between gap-3 text-[13px]">
            <span className="min-w-0 truncate text-ink">{r.label}</span>
            <span className="shrink-0 font-medium text-ink num">{r.value}</span>
          </div>
          <div className="h-2 w-full rounded-full bg-surface-3">
            <div className="h-full rounded-r-[4px] rounded-l-[2px] transition-[filter]" style={{ width: `${(r.value / max) * 100}%`, background: 'var(--series-1)', filter: hover === r.key ? 'brightness(1.15)' : undefined, minWidth: 4 }} />
          </div>
          {hover === r.key && r.detail && (
            <div className="pointer-events-none absolute right-0 top-full z-10 mt-1 max-w-[320px] rounded-md border border-line bg-surface px-2.5 py-1.5 text-[12px] text-ink-2 shadow-lg">{r.detail}</div>
          )}
        </li>
      ))}
    </ul>
  )
}

/* ---------------------------------------------------------------- stage outcome matrix */
type Outcome = 'passed' | 'warning' | 'failed' | 'skipped'
const OUTCOME: Record<Outcome, { label: string; Icon: typeof CheckCircle2; cell: string }> = {
  passed: { label: 'Passed', Icon: CheckCircle2, cell: 'bg-good-soft text-good-ink' },
  warning: { label: 'Needs attention', Icon: AlertTriangle, cell: 'bg-warn-soft text-warn-ink' },
  failed: { label: 'Failed', Icon: XCircle, cell: 'bg-bad-soft text-bad-ink' },
  skipped: { label: 'Not run (stopped earlier)', Icon: CircleSlash, cell: 'bg-surface-3 text-ink-2' },
}

export function StageMatrix({ rows }: { rows: { key: string; label: string; passed: number; warning: number; failed: number; skipped: number }[] }) {
  if (!rows.length) return <p className="text-[13px] text-ink-3">No invoice has been processed yet.</p>
  const cols: Outcome[] = ['passed', 'warning', 'failed', 'skipped']
  return (
    <div className="overflow-x-auto scroll-thin">
      <table className="w-full border-separate border-spacing-[3px] text-[13px]">
        <thead>
          <tr>
            <th className="px-2 py-1.5 text-left text-[12px] font-semibold uppercase tracking-wide text-ink-3">Stage</th>
            {cols.map((c) => {
              const O = OUTCOME[c]
              return (
                <th key={c} className="px-2 py-1.5 text-center text-[12px] font-semibold text-ink-3" title={O.label}>
                  <span className="inline-flex items-center gap-1"><O.Icon className="size-3.5" />{O.label.split(' ')[0]}</span>
                </th>
              )
            })}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.key}>
              <td className="whitespace-nowrap px-2 py-1.5 text-ink">{r.label}</td>
              {cols.map((c) => (
                <td key={c} title={`${r.label}: ${r[c]} invoice(s) ${OUTCOME[c].label.toLowerCase()}`}
                  className={cx('min-w-[64px] rounded-md px-2 py-1.5 text-center font-medium num', r[c] ? OUTCOME[c].cell : 'text-ink-3')}>
                  {r[c] || '·'}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
