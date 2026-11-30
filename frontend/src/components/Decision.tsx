import { AlertOctagon, AlertTriangle, CheckCircle2, CircleSlash, Lightbulb, PauseCircle, ServerCrash } from 'lucide-react'
import { dateTime } from '../lib/format'
import type { Decision, DocumentInfo } from '../lib/types'
import { Badge, CodeChip, categoryInfo, cx, ruleOf, useRules } from './ui'

/** Renders the engine's explanation exactly as recorded (each line comes from stored evidence). */
export function Explanation({ text, compact }: { text: string | null; compact?: boolean }) {
  if (!text) return <p className="text-[13px] text-ink-3">No explanation recorded.</p>
  const lines = text.split('\n')
  const stageLines = lines.filter((l) => /^\s*[✓⚠]/.test(l))
  const shownStages = compact ? stageLines.slice(0, 0) : stageLines
  return (
    <div className="space-y-1.5 text-[13.5px] leading-relaxed">
      {lines.map((l, i) => {
        const t = l.trim()
        if (!t) return null
        if (/^[✓⚠]/.test(t)) {
          if (!shownStages.includes(l)) return null
          const ok = t.startsWith('✓')
          const body = t.slice(1).trim()
          const [stage, ...rest] = body.split(': ')
          return (
            <p key={i} className="flex gap-2 text-[13px] text-ink-2">
              {ok ? <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-good" /> : <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warn" />}
              <span><span className="font-medium text-ink">{stage}</span>{rest.length ? `: ${rest.join(': ')}` : ''}</span>
            </p>
          )
        }
        if (t.startsWith('•')) {
          const m = /^•\s*\[([A-Z0-9_]+)\s+—\s+([^\]]+)\]\s*(.*)$/.exec(t)
          if (m) {
            return (
              <div key={i} className="flex flex-wrap items-start gap-2 rounded-md bg-surface-2 px-3 py-2">
                <CodeChip code={m[1]} />
                <span className="min-w-0 flex-1 text-[13px] text-ink-2">{m[3]}</span>
              </div>
            )
          }
          return <p key={i} className="pl-3 text-[13px] text-ink-2">{t}</p>
        }
        return <p key={i} className={cx(i === 0 ? 'font-medium text-ink' : 'text-ink-2')}>{t}</p>
      })}
    </div>
  )
}

/** Warnings recorded when the file was accepted (repaired PDF, active content, blank pages, identical file seen before). */
export function UploadWarnings({ doc }: { doc: DocumentInfo | undefined | null }) {
  const w = (doc?.validation_details?.warnings as string[] | undefined) ?? []
  if (!w.length) return null
  return (
    <div className="mb-5 flex gap-3 rounded-lg border border-warn/45 bg-warn-soft px-4 py-3 text-[13px] text-warn-ink" role="status">
      <AlertTriangle className="mt-0.5 size-4 shrink-0" />
      <div>
        <p className="font-semibold">Accepted with {w.length === 1 ? 'a warning' : `${w.length} warnings`}</p>
        <ul className="mt-0.5 list-disc pl-4">{w.map((x, i) => <li key={i}>{x}</li>)}</ul>
      </div>
    </div>
  )
}

/** Callouts for states that must never be mistaken for an ordinary finding. */
export function SpecialStates({ codes, hold, holdReason }: { codes: string[]; hold?: boolean; holdReason?: string | null }) {
  return (
    <>
      {codes.includes('PROCESSING_ERROR') && (
        <Callout tone="bad" icon={<ServerCrash className="size-5" />} title="Processing error — automatic checks did not complete">
          A pipeline stage crashed, so the checks after it never ran. Nothing was approved on partial evidence; any PO reservation or
          exception-memory use from the failed attempt was released. Re-process the document, or review manually.
        </Callout>
      )}
      {codes.includes('PIPELINE_INCOMPLETE') && (
        <Callout tone="serious" icon={<CircleSlash className="size-5" />} title="Pipeline incomplete — not every check ran">
          The decision engine fails closed: an invoice is approved only when every required stage produced evidence. Re-process the document.
        </Callout>
      )}
      {hold && (
        <Callout tone="hold" icon={<PauseCircle className="size-5" />} title="Payment hold — approval basis was revoked after approval">
          {holdReason ?? 'An exception-memory record this approval relied on was revoked afterwards.'} The approval is not reversed silently; do not pay
          until the remediation task is resolved.
        </Callout>
      )}
    </>
  )
}

function Callout({ tone, icon, title, children }: { tone: 'bad' | 'serious' | 'hold'; icon: React.ReactNode; title: string; children: React.ReactNode }) {
  const cls = { bad: 'border-bad/30 bg-bad-soft text-bad-ink', serious: 'border-serious/35 bg-serious-soft text-serious-ink', hold: 'border-hold/30 bg-hold-soft text-hold-ink' }[tone]
  return (
    <div className={cx('mb-3 flex gap-3 rounded-lg border px-4 py-3', cls)} role="status">
      <span className="mt-0.5 shrink-0">{icon}</span>
      <div className="text-[13px]">
        <p className="font-semibold">{title}</p>
        <p className="mt-0.5 opacity-90">{children}</p>
      </div>
    </div>
  )
}

export function DecisionSummary({ decision, compact, hold, holdReason }: { decision: Decision; compact?: boolean; hold?: boolean; holdReason?: string | null }) {
  const rules = useRules()
  const r = decision.report
  const codes = decision.codes ?? []
  return (
    <div>
      <SpecialStates codes={codes} hold={hold} holdReason={holdReason} />
      <Explanation text={decision.explanation} compact={compact} />
      {decision.recommended_action && (
        <div className="mt-3 flex gap-2.5 rounded-lg border border-accent/25 bg-accent-soft px-3.5 py-2.5 text-[13px] text-accent-ink">
          <Lightbulb className="mt-0.5 size-4 shrink-0" />
          <span><span className="font-semibold">Recommended action:</span> {decision.recommended_action}</span>
        </div>
      )}
      {!compact && codes.length > 0 && (
        <div className="mt-4">
          <p className="mb-2 text-[12px] font-semibold uppercase tracking-wide text-ink-3">What each open finding means</p>
          <ul className="space-y-1.5">
            {codes.map((c) => {
              const info = ruleOf(rules.data, c)
              const cat = categoryInfo(info.category)
              return (
                <li key={c} className="flex flex-wrap items-center gap-2 text-[13px]">
                  <CodeChip code={c} />
                  <Badge tone={cat.tone}>{cat.label}</Badge>
                  <span className="text-ink-2">{info.actions.join('; ')}</span>
                </li>
              )
            })}
          </ul>
        </div>
      )}
      {r && (
        <div className="mt-4 flex flex-wrap gap-x-5 gap-y-1 border-t border-line pt-3 text-[12.5px] text-ink-3">
          {!compact && <span className="num"><span className="font-semibold text-ink">{r.summary.passed}</span> of {r.summary.checks} checks passed</span>}
          {r.summary.failed > 0 && <span className="num text-bad-ink">{r.summary.failed} failed</span>}
          {r.summary.warnings + r.summary.uncertain > 0 && <span className="num text-warn-ink">{r.summary.warnings + r.summary.uncertain} need attention</span>}
          {r.summary.resolved > 0 && <span className="num text-good-ink">{r.summary.resolved} resolved</span>}
          <span>evidence run #{r.run_no}</span>
          <span>decided by {decision.decided_by ?? r.decided_by} · {dateTime(decision.decided_at)}</span>
          {r.memory_used.length > 0 && <span className="inline-flex items-center gap-1"><AlertOctagon className="size-3.5" />uses {r.memory_used.map((m) => `EXM-${m.split(':')[1].padStart(4, '0')}`).join(', ')}</span>}
        </div>
      )}
    </div>
  )
}
