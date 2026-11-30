import { useQuery } from '@tanstack/react-query'
import {
  AlertTriangle, Ban, CheckCircle2, CircleDashed, CircleSlash, Clock, Loader2, PauseCircle, RefreshCw, X, XCircle,
} from 'lucide-react'
import {
  createContext, useCallback, useContext, useEffect, useState, type ButtonHTMLAttributes, type InputHTMLAttributes,
  type ReactNode, type SelectHTMLAttributes, type TextareaHTMLAttributes,
} from 'react'
import { ApiError, api } from '../lib/api'
import { humanize } from '../lib/format'
import type { StageStatus } from '../lib/types'

export function cx(...c: (string | false | null | undefined)[]) { return c.filter(Boolean).join(' ') }

/* ------------------------------------------------------------------ layout primitives */
export function Card({ title, subtitle, actions, children, className, padded = true, id }: {
  title?: ReactNode; subtitle?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; padded?: boolean; id?: string
}) {
  return (
    <section id={id} className={cx('rounded-xl border border-line bg-surface shadow-[0_1px_2px_rgba(16,24,40,.04)]', className)}>
      {(title || actions) && (
        <header className="flex flex-wrap items-start justify-between gap-3 border-b border-line px-5 py-3.5">
          <div className="min-w-0">
            {title && <h2 className="text-[15px] font-semibold text-ink">{title}</h2>}
            {subtitle && <p className="mt-0.5 text-[13px] text-ink-3">{subtitle}</p>}
          </div>
          {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
        </header>
      )}
      <div className={padded ? 'p-5' : ''}>{children}</div>
    </section>
  )
}

export function PageHeader({ title, subtitle, actions, crumbs }: { title: ReactNode; subtitle?: ReactNode; actions?: ReactNode; crumbs?: ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0">
        {crumbs && <div className="mb-1 text-[13px] text-ink-3">{crumbs}</div>}
        <h1 className="text-[22px] font-semibold tracking-tight text-ink">{title}</h1>
        {subtitle && <p className="mt-1 max-w-3xl text-[13.5px] text-ink-2">{subtitle}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  )
}

/* ------------------------------------------------------------------ buttons & inputs */
type Variant = 'primary' | 'secondary' | 'ghost' | 'danger' | 'success'
const VARIANTS: Record<Variant, string> = {
  primary: 'bg-accent text-white hover:brightness-110 border-transparent',
  secondary: 'bg-surface text-ink border-line-strong hover:bg-surface-2',
  ghost: 'bg-transparent text-ink-2 border-transparent hover:bg-surface-3 hover:text-ink',
  danger: 'bg-bad text-white border-transparent hover:brightness-110',
  success: 'bg-good-ink text-white border-transparent hover:brightness-110 dark:bg-good dark:text-black',
}

export function Button({ variant = 'secondary', size = 'md', loading, icon, children, className, disabled, ...rest }:
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: 'sm' | 'md'; loading?: boolean; icon?: ReactNode }) {
  return (
    <button
      {...rest}
      disabled={disabled || loading}
      className={cx(
        'inline-flex items-center justify-center gap-1.5 rounded-lg border font-medium transition focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:cursor-not-allowed disabled:opacity-50',
        size === 'sm' ? 'h-8 px-2.5 text-[13px]' : 'h-9 px-3.5 text-[13.5px]',
        VARIANTS[variant], className,
      )}
    >
      {loading ? <Loader2 className="size-4 animate-spin" /> : icon}
      {children}
    </button>
  )
}

const inputCls = 'rounded-lg border border-line-strong bg-surface px-3 text-[13.5px] text-ink placeholder:text-ink-3 focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/20 disabled:opacity-60'
/** full width unless the caller sets a width */
const widthOf = (c?: string) => (c && /(^|\s)w-/.test(c) ? '' : 'w-full')
export function Input(props: InputHTMLAttributes<HTMLInputElement>) {
  return <input {...props} className={cx(inputCls, 'h-9', widthOf(props.className), props.className)} />
}
export function Textarea(props: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea {...props} className={cx(inputCls, 'py-2 leading-relaxed', widthOf(props.className), props.className)} />
}
export function Select(props: SelectHTMLAttributes<HTMLSelectElement>) {
  return <select {...props} className={cx(inputCls, 'h-9 pr-8', widthOf(props.className), props.className)} />
}
export function Field({ label, hint, children, error }: { label: ReactNode; hint?: ReactNode; children: ReactNode; error?: string | null }) {
  return (
    <label className="block">
      <span className="mb-1 block text-[12.5px] font-medium text-ink-2">{label}</span>
      {children}
      {hint && !error && <span className="mt-1 block text-[12px] text-ink-3">{hint}</span>}
      {error && <span className="mt-1 block text-[12px] text-bad-ink">{error}</span>}
    </label>
  )
}

/* ------------------------------------------------------------------ status language */
export type Tone = 'good' | 'warn' | 'bad' | 'serious' | 'hold' | 'accent' | 'neutral'
const TONES: Record<Tone, string> = {
  good: 'bg-good-soft text-good-ink border-good/25',
  warn: 'bg-warn-soft text-warn-ink border-warn/35',
  bad: 'bg-bad-soft text-bad-ink border-bad/25',
  serious: 'bg-serious-soft text-serious-ink border-serious/30',
  hold: 'bg-hold-soft text-hold-ink border-hold/30',
  accent: 'bg-accent-soft text-accent-ink border-accent/25',
  neutral: 'bg-surface-3 text-ink-2 border-line',
}

export function Badge({ tone = 'neutral', icon, children, className, title }: { tone?: Tone; icon?: ReactNode; children: ReactNode; className?: string; title?: string }) {
  return (
    <span title={title} className={cx('inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[12px] font-medium leading-5', TONES[tone], className)}>
      {icon}
      {children}
    </span>
  )
}

const STATUS: Record<string, { tone: Tone; label: string; Icon: typeof CheckCircle2 }> = {
  APPROVED: { tone: 'good', label: 'Approved', Icon: CheckCircle2 },
  PENDING: { tone: 'warn', label: 'Pending review', Icon: Clock },
  REJECTED: { tone: 'bad', label: 'Rejected', Icon: XCircle },
  PROCESSING: { tone: 'accent', label: 'Processing', Icon: Loader2 },
  SUPERSEDED: { tone: 'neutral', label: 'Superseded', Icon: CircleSlash },
  HOLD: { tone: 'hold', label: 'Payment hold', Icon: PauseCircle },
}

/** Invoice status. `hold` marks an APPROVED invoice whose approval basis was revoked afterwards. */
export function StatusBadge({ status, hold, size = 'md' }: { status: string; hold?: boolean; size?: 'md' | 'lg' }) {
  const s = STATUS[status] ?? { tone: 'neutral' as Tone, label: humanize(status), Icon: CircleDashed }
  const big = size === 'lg' ? 'px-3 py-1 text-[13.5px]' : ''
  return (
    <span className="inline-flex items-center gap-1.5">
      <Badge tone={s.tone} className={big} icon={<s.Icon className={cx(size === 'lg' ? 'size-4' : 'size-3.5', status === 'PROCESSING' && 'animate-spin')} />}>{s.label}</Badge>
      {hold && <Badge tone="hold" className={big} icon={<PauseCircle className={size === 'lg' ? 'size-4' : 'size-3.5'} />}>Payment hold</Badge>}
    </span>
  )
}

const JOB: Record<string, { tone: Tone; label: string }> = {
  queued: { tone: 'neutral', label: 'Queued' }, running: { tone: 'accent', label: 'Running' },
  completed: { tone: 'good', label: 'Completed' }, completed_with_errors: { tone: 'serious', label: 'Completed with errors' },
  failed: { tone: 'bad', label: 'Failed' }, rejected: { tone: 'bad', label: 'Upload rejected' },
}
export function JobBadge({ status }: { status: string }) {
  const s = JOB[status] ?? { tone: 'neutral' as Tone, label: humanize(status) }
  return <Badge tone={s.tone} icon={status === 'running' ? <Loader2 className="size-3.5 animate-spin" /> : undefined}>{s.label}</Badge>
}

export function StageIcon({ status, className }: { status: StageStatus | string; className?: string }) {
  const c = cx('size-[18px] shrink-0', className)
  switch (status) {
    case 'passed': return <CheckCircle2 className={cx(c, 'text-good')} aria-label="passed" />
    case 'warning': return <AlertTriangle className={cx(c, 'text-warn')} aria-label="needs attention" />
    case 'failed': return <XCircle className={cx(c, 'text-bad')} aria-label="failed" />
    case 'running': return <Loader2 className={cx(c, 'animate-spin text-accent')} aria-label="running" />
    case 'skipped': return <CircleSlash className={cx(c, 'text-ink-3')} aria-label="skipped" />
    default: return <CircleDashed className={cx(c, 'text-line-strong')} aria-label="pending" />
  }
}

/* ------------------------------------------------------------------ finding codes (labels from the backend catalogue) */
export interface RuleInfo { category: 'reject' | 'blocking' | 'overridable'; label: string; actions: string[]; vendor_actionable: boolean }
export function useRules() {
  return useQuery({
    queryKey: ['rules'],
    queryFn: () => api.get<{ rules: Record<string, RuleInfo> }>('/rules').then((r) => r.rules),
    staleTime: Infinity,
  })
}
export function ruleOf(rules: Record<string, RuleInfo> | undefined, code: string): RuleInfo {
  return rules?.[code] ?? { category: 'blocking', label: humanize(code), actions: ['Review manually'], vendor_actionable: false }
}
const CATEGORY: Record<RuleInfo['category'], { tone: Tone; label: string; Icon: typeof Ban }> = {
  reject: { tone: 'bad', label: 'Definitive — rejects', Icon: Ban },
  blocking: { tone: 'serious', label: 'Blocking — must be fixed', Icon: AlertTriangle },
  overridable: { tone: 'warn', label: 'Reviewer may approve with reason', Icon: Clock },
}
export function categoryInfo(c: RuleInfo['category']) { return CATEGORY[c] }

export function CodeChip({ code, withCategory }: { code: string; withCategory?: boolean }) {
  const { data } = useRules()
  const r = ruleOf(data, code)
  const c = CATEGORY[r.category]
  return (
    <Badge tone={c.tone} icon={<c.Icon className="size-3.5" />} title={`${code} · ${c.label}${r.actions.length ? ` · ${r.actions.join('; ')}` : ''}`}>
      {r.label}{withCategory && <span className="font-normal opacity-80">· {r.category}</span>}
    </Badge>
  )
}

/* ------------------------------------------------------------------ confidence */
export function Confidence({ value, compact }: { value: number | null | undefined; compact?: boolean }) {
  if (value === null || value === undefined) return <span className="text-ink-3">—</span>
  const tone = value >= 0.9 ? 'bg-good' : value >= 0.7 ? 'bg-warn' : 'bg-bad'
  const text = value >= 0.9 ? 'text-good-ink' : value >= 0.7 ? 'text-warn-ink' : 'text-bad-ink'
  return (
    <span className="inline-flex items-center gap-1.5 num" title={`Confidence ${(value * 100).toFixed(1)}%`}>
      {!compact && (
        <span className="h-1.5 w-12 overflow-hidden rounded-full bg-surface-3">
          <span className={cx('block h-full rounded-full', tone)} style={{ width: `${Math.max(4, value * 100)}%` }} />
        </span>
      )}
      <span className={cx('text-[12.5px] font-medium', text)}>{Math.round(value * 100)}%</span>
    </span>
  )
}

/* ------------------------------------------------------------------ states */
export function Spinner({ label }: { label?: string }) {
  return <span className="inline-flex items-center gap-2 text-ink-3"><Loader2 className="size-4 animate-spin" />{label}</span>
}
export function Loading({ label = 'Loading…', rows = 3 }: { label?: string; rows?: number }) {
  return (
    <div className="space-y-2.5 p-1" aria-busy="true" aria-label={label}>
      {Array.from({ length: rows }).map((_, i) => (
        <div key={i} className="h-4 animate-soft-pulse rounded bg-surface-3" style={{ width: `${92 - i * 13}%` }} />
      ))}
    </div>
  )
}
export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const msg = error instanceof ApiError ? error.message : error instanceof Error ? error.message : 'Something went wrong'
  const status = error instanceof ApiError ? error.status : undefined
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-bad/25 bg-bad-soft px-4 py-3 text-[13.5px] text-bad-ink" role="alert">
      <span className="flex items-center gap-2"><XCircle className="size-4 shrink-0" />{status === 403 ? 'Not permitted for your role: ' : status === 401 ? 'Not signed in: ' : ''}{msg}</span>
      {onRetry && <Button size="sm" icon={<RefreshCw className="size-3.5" />} onClick={onRetry}>Retry</Button>}
    </div>
  )
}
export function Empty({ icon, title, body, action }: { icon?: ReactNode; title: string; body?: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center px-6 py-12 text-center">
      {icon && <div className="mb-3 rounded-full bg-surface-3 p-3 text-ink-3">{icon}</div>}
      <p className="text-[14px] font-medium text-ink">{title}</p>
      {body && <p className="mt-1 max-w-md text-[13px] text-ink-3">{body}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  )
}

/* ------------------------------------------------------------------ tabs */
export function Tabs<T extends string>({ tabs, value, onChange }: { tabs: { key: T; label: ReactNode; count?: number | null }[]; value: T; onChange: (v: T) => void }) {
  return (
    <div role="tablist" className="flex gap-1 overflow-x-auto border-b border-line scroll-thin">
      {tabs.map((t) => (
        <button
          key={t.key} role="tab" aria-selected={value === t.key} onClick={() => onChange(t.key)}
          className={cx('-mb-px flex items-center gap-1.5 whitespace-nowrap border-b-2 px-3 py-2.5 text-[13.5px] font-medium transition',
            value === t.key ? 'border-accent text-accent-ink' : 'border-transparent text-ink-2 hover:text-ink')}
        >
          {t.label}
          {t.count !== undefined && t.count !== null && <span className="rounded-full bg-surface-3 px-1.5 text-[11.5px] text-ink-2 num">{t.count}</span>}
        </button>
      ))}
    </div>
  )
}

/* ------------------------------------------------------------------ modal */
export function Modal({ open, title, subtitle, onClose, children, footer, wide }: {
  open: boolean; title: ReactNode; subtitle?: ReactNode; onClose: () => void; children: ReactNode; footer?: ReactNode; wide?: boolean
}) {
  useEffect(() => {
    if (!open) return
    const h = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [open, onClose])
  if (!open) return null
  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/40 p-4 pt-[8vh]" onMouseDown={onClose}>
      <div role="dialog" aria-modal="true" onMouseDown={(e) => e.stopPropagation()}
        className={cx('animate-enter w-full rounded-xl border border-line bg-surface shadow-2xl', wide ? 'max-w-3xl' : 'max-w-lg')}>
        <div className="flex items-start justify-between gap-4 border-b border-line px-5 py-4">
          <div>
            <h3 className="text-[16px] font-semibold text-ink">{title}</h3>
            {subtitle && <p className="mt-0.5 text-[13px] text-ink-3">{subtitle}</p>}
          </div>
          <button onClick={onClose} className="rounded-md p-1 text-ink-3 hover:bg-surface-3 hover:text-ink" aria-label="Close"><X className="size-4" /></button>
        </div>
        <div className="max-h-[65vh] overflow-y-auto px-5 py-4 scroll-thin">{children}</div>
        {footer && <div className="flex flex-wrap justify-end gap-2 border-t border-line px-5 py-3">{footer}</div>}
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------ toasts */
interface Toast { id: number; tone: 'good' | 'bad' | 'warn' | 'accent'; title: string; body?: string }
const ToastCtx = createContext<(t: Omit<Toast, 'id'>) => void>(() => {})
export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<Toast[]>([])
  const push = useCallback((t: Omit<Toast, 'id'>) => {
    const id = Date.now() + Math.random()
    setItems((x) => [...x, { ...t, id }])
    setTimeout(() => setItems((x) => x.filter((i) => i.id !== id)), t.tone === 'bad' || t.tone === 'warn' ? 9000 : 4500)
  }, [])
  const icon = { good: CheckCircle2, bad: XCircle, warn: AlertTriangle, accent: RefreshCw }
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-[380px] max-w-[calc(100vw-2rem)] flex-col gap-2" aria-live="polite">
        {items.map((t) => {
          const I = icon[t.tone]
          return (
            <div key={t.id} className={cx('animate-enter pointer-events-auto flex gap-3 rounded-lg border bg-surface p-3.5 shadow-lg',
              t.tone === 'good' ? 'border-good/40' : t.tone === 'bad' ? 'border-bad/40' : t.tone === 'warn' ? 'border-warn/50' : 'border-accent/40')}>
              <I className={cx('mt-0.5 size-4 shrink-0', t.tone === 'good' ? 'text-good' : t.tone === 'bad' ? 'text-bad' : t.tone === 'warn' ? 'text-warn' : 'text-accent')} />
              <div className="min-w-0 text-[13px]">
                <p className="font-medium text-ink">{t.title}</p>
                {t.body && <p className="mt-0.5 break-words text-ink-2">{t.body}</p>}
              </div>
              <button className="ml-auto self-start text-ink-3 hover:text-ink" onClick={() => setItems((x) => x.filter((i) => i.id !== t.id))} aria-label="Dismiss"><X className="size-3.5" /></button>
            </div>
          )
        })}
      </div>
    </ToastCtx.Provider>
  )
}
export function useToast() { return useContext(ToastCtx) }

/* ------------------------------------------------------------------ key/value grid */
export function KV({ items, cols = 2 }: { items: [ReactNode, ReactNode][]; cols?: 1 | 2 | 3 | 4 }) {
  const grid = { 1: 'sm:grid-cols-1', 2: 'sm:grid-cols-2', 3: 'sm:grid-cols-3', 4: 'sm:grid-cols-2 lg:grid-cols-4' }[cols]
  return (
    <dl className={cx('grid grid-cols-1 gap-x-6 gap-y-3', grid)}>
      {items.map(([k, v], i) => (
        <div key={i} className="min-w-0">
          <dt className="text-[12px] font-medium uppercase tracking-wide text-ink-3">{k}</dt>
          <dd className="mt-0.5 break-words text-[13.5px] text-ink">{v ?? '—'}</dd>
        </div>
      ))}
    </dl>
  )
}

/* ------------------------------------------------------------------ table shell */
export function Table({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className={cx('overflow-x-auto scroll-thin', className)}>
      <table className="w-full border-collapse text-left text-[13.5px]">{children}</table>
    </div>
  )
}
export function Th({ children, className, right }: { children?: ReactNode; className?: string; right?: boolean }) {
  return <th className={cx('whitespace-nowrap border-b border-line bg-surface-2 px-4 py-2.5 text-[12px] font-semibold uppercase tracking-wide text-ink-3', right && 'text-right', className)}>{children}</th>
}
export function Td({ children, className, right }: { children?: ReactNode; className?: string; right?: boolean }) {
  return <td className={cx('border-b border-line px-4 py-3 align-top text-ink', right && 'text-right num', className)}>{children}</td>
}
