import { useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, FileWarning, Play, Radio, RefreshCw, RotateCcw, WifiOff } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { DecisionSummary, UploadWarnings } from '../components/Decision'
import { InvoiceProgress, StageTimeline } from '../components/StageTimeline'
import { Button, Card, ErrorState, JobBadge, Loading, PageHeader, StatusBadge, cx } from '../components/ui'
import { useAction } from '../lib/actions'
import { api, streamEvents } from '../lib/api'
import { JOB_DONE, followRun, type Connection } from '../lib/live'
import { replayStep } from '../lib/replay'
import { useSession } from '../lib/session'
import { bytes, duration, inr, parseTs, time } from '../lib/format'
import type { Decision, DocumentInfo, JobSnapshot } from '../lib/types'

const STEP_MS = 320 // replay pace: the stream samples every 0.5 s, so fast stages arrive together

export default function RunViewRoute() {
  const { jobId = '' } = useParams()
  return <RunView key={jobId} jobId={jobId} />
}

function RunView({ jobId }: { jobId: string }) {
  const qc = useQueryClient()
  const [snap, setSnap] = useState<JobSnapshot | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [conn, setConn] = useState<Connection | 'done'>('connecting')
  const [offline, setOffline] = useState(() => typeof navigator !== 'undefined' && navigator.onLine === false)
  useEffect(() => {
    const down = () => setOffline(true)
    const up = () => setOffline(false)
    window.addEventListener('offline', down)
    window.addEventListener('online', up)
    return () => { window.removeEventListener('offline', down); window.removeEventListener('online', up) }
  }, [])
  const nav = useNavigate()
  const { can } = useSession()
  const [cursor, setCursor] = useState<number | null>(0)
  const replayDecided = useRef(false)

  // 1) live stream (SSE over fetch); falls back to polling and rides out server restarts / network drops
  useEffect(() => {
    const ctrl = new AbortController()
    followRun({
      stream: (onSnap, signal, onActivity) => streamEvents(`/jobs/${jobId}/events`, (ev, data) => { if (ev === 'snapshot') onSnap(data as JobSnapshot) }, signal, onActivity),
      snapshot: () => api.get<JobSnapshot>(`/jobs/${jobId}/snapshot`),
      onSnapshot: setSnap,
      onConnection: setConn,
    }, ctrl.signal).then(() => setConn('done')).catch((e) => { if (!ctrl.signal.aborted) setError(e) })
    return () => ctrl.abort()
  }, [jobId])

  const stages = useMemo(() => snap?.job.stages ?? [], [snap])
  const stageKeys = useMemo(() => stages.map((s) => s.key), [stages])
  const done = !!snap && JOB_DONE.includes(snap.job.status)

  // 2) replay: a run that finished a while ago is shown complete at once; a live one is revealed stage by stage
  useEffect(() => {
    if (!snap || replayDecided.current) return
    replayDecided.current = true
    const fin = parseTs(snap.job.finished_at)
    if (done && fin && Date.now() - fin.getTime() > 20000) setCursor(null)
  }, [snap, done])

  useEffect(() => {
    const step = replayStep(stages, cursor, done, STEP_MS)
    if (!step) return
    const t = setTimeout(() => setCursor(step.next), step.delayMs)
    return () => clearTimeout(t)
  }, [cursor, stages, done])

  const revealedAll = cursor === null
  useEffect(() => { if (done && revealedAll) qc.invalidateQueries({ queryKey: ['metrics'] }) }, [done, revealedAll, qc])

  // An interrupted / failed run (or one whose invoice hit a processing error) can be run again on the stored document.
  const canReprocess = done && can('reprocess') && !!snap && snap.job.status !== 'rejected' &&
    (snap.job.status === 'failed' || snap.invoices.some((i) => i.decision_codes.includes('PROCESSING_ERROR')))
  const reprocess = useAction(
    () => api.post<{ job_id: string }>(`/documents/${snap!.job.document_id}/reprocess`, { reason: `Re-process after interrupted run ${jobId.slice(0, 8)}` }),
    { success: 'Re-processing started', onSuccess: (r) => nav(`/runs/${r.job_id}`) })

  const doc = useQuery({
    queryKey: ['document', snap?.job.document_id],
    queryFn: () => api.get<{ document: DocumentInfo }>(`/documents/${snap!.job.document_id}`).then((r) => r.document),
    enabled: !!snap,
  })
  const decisions = useQueries({
    queries: (done && revealedAll ? snap?.invoices ?? [] : []).map((i) => ({
      queryKey: ['decision', i.id], queryFn: () => api.get<Decision>(`/invoices/${i.id}/decision`),
    })),
  })

  // elapsed clock
  const [, tick] = useState(0)
  useEffect(() => { if (done) return; const t = setInterval(() => tick((x) => x + 1), 250); return () => clearInterval(t) }, [done])
  const start = parseTs(snap?.job.started_at ?? snap?.job.created_at)
  const end = parseTs(snap?.job.finished_at)
  const elapsed = start ? (end ?? new Date()).getTime() - start.getTime() : null

  // event log gated by the replay cursor
  const events = useMemo(() => {
    const all = snap?.events ?? []
    if (cursor === null) return all
    return all.filter((e) => !e.stage || stageKeys.indexOf(e.stage) === -1 || stageKeys.indexOf(e.stage) <= cursor)
  }, [snap, cursor, stageKeys])
  const logRef = useRef<HTMLDivElement>(null)
  useEffect(() => { logRef.current?.scrollTo({ top: logRef.current.scrollHeight, behavior: 'smooth' }) }, [events.length])

  if (error) return <><PageHeader title="Processing run" /><ErrorState error={error} onRetry={() => window.location.reload()} /></>
  if (!snap) return <><PageHeader title="Processing run" subtitle="Connecting to the live stream…" /><Card><Loading rows={6} /></Card></>

  const rejectedUpload = snap.job.status === 'rejected'
  return (
    <>
      <PageHeader
        crumbs={<Link to="/runs" className="hover:underline">Run history</Link>}
        title={doc.data?.original_filename ?? 'Processing run'}
        subtitle={<span className="inline-flex flex-wrap items-center gap-x-3 gap-y-1">
          <JobBadge status={snap.job.status} />
          {conn === 'live' && !done && !offline && <span className="inline-flex items-center gap-1 text-[12.5px] font-medium text-accent-ink"><Radio className="size-3.5 animate-soft-pulse" />live</span>}
          {(conn === 'reconnecting' || (offline && conn !== 'done')) && <span className="inline-flex items-center gap-1 rounded-full bg-warn-soft px-2 text-[12.5px] font-medium text-warn-ink" role="status"><WifiOff className="size-3.5" />Reconnecting… {offline ? 'your network is offline' : 'the server is unavailable'}; retrying</span>}
          {done && cursor !== null && <span className="inline-flex items-center gap-1 text-[12.5px] font-medium text-accent-ink" title="The run finished faster than the eye can follow; its recorded stages are being replayed in order">
            <Play className="size-3.5" />replaying recorded stages</span>}
          <span className="text-ink-3 num">elapsed {duration(elapsed)}</span>
          {doc.data && <span className="text-ink-3">{doc.data.detected_type?.toUpperCase()} · {doc.data.page_count ?? '?'} page(s) · {bytes(doc.data.file_size)} · uploaded by {doc.data.uploaded_by}</span>}
        </span>}
        actions={revealedAll && done ? <>
          {canReprocess && <Button variant="primary" icon={<RefreshCw className="size-4" />} loading={reprocess.isPending} onClick={() => reprocess.mutate(undefined)}>Re-process document</Button>}
          <Button icon={<RotateCcw className="size-4" />} onClick={() => setCursor(0)}>Replay run</Button></>
          : cursor !== null ? <Button variant="ghost" icon={<Play className="size-4" />} onClick={() => setCursor(null)}>Skip animation</Button> : null}
      />

      <UploadWarnings doc={doc.data} />
      {snap.invoices.length > 1 && (
        <Card className="mb-5" title={`${snap.invoices.length} invoices found in this document`} subtitle="Each invoice is checked and decided independently">
          <InvoiceProgress invoices={snap.invoices} cursor={cursor} stageKeys={stageKeys} />
        </Card>
      )}

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
        <Card title="Pipeline" subtitle="Every stage as it executes, run as a LangGraph state graph (stages are nodes, early stops are conditional edges); summaries come from the stored evidence">
          <StageTimeline stages={stages} invoices={snap.invoices} cursor={cursor} />
          {snap.job.error && <div className="mt-3"><ErrorState error={new Error(snap.job.error)} /></div>}
        </Card>

        <div className="space-y-5">
          {rejectedUpload && doc.data && (
            <Card title="Upload rejected — no invoice was created">
              <div className="flex gap-3">
                <FileWarning className="mt-0.5 size-5 shrink-0 text-bad" />
                <div className="text-[13.5px]">
                  <p className="font-medium text-ink">{doc.data.validation_reason}</p>
                  {doc.data.corrective_action && <p className="mt-1 text-ink-2"><span className="font-medium">What to do:</span> {doc.data.corrective_action}</p>}
                  {doc.data.validation_code && <p className="mt-2 text-[12px] text-ink-3">Code {doc.data.validation_code} · no financial decision is made on a rejected upload</p>}
                </div>
              </div>
            </Card>
          )}

          {done && revealedAll && snap.invoices.map((inv, n) => {
            const d = decisions[n]?.data
            return (
              <Card key={inv.id} className="animate-enter"
                title={<span className="flex flex-wrap items-center gap-2">{snap.invoices.length > 1 && <span>Invoice {n + 1}:</span>}Decision <StatusBadge status={inv.status} /></span>}
                subtitle={`${inv.public_id} · ${inv.invoice_number ?? 'no invoice number'} · ${inv.vendor_name ?? 'vendor not identified'} · ${inr(inv.grand_total)}`}
                actions={<Link to={`/invoices/${inv.id}`}><Button size="sm" variant="primary" icon={<ArrowRight className="size-3.5" />}>Open invoice</Button></Link>}>
                {d ? <DecisionSummary decision={d} compact /> : <Loading rows={3} />}
              </Card>
            )
          })}

          <Card title="Live event log" subtitle="Audit trail entries written by this run" padded={false}>
            <div ref={logRef} className="max-h-[460px] overflow-y-auto px-4 py-3 font-mono text-[12px] leading-relaxed scroll-thin">
              {events.map((e) => (
                <div key={e.id} className="animate-enter flex gap-3 border-b border-line/60 py-1 last:border-0">
                  <span className="shrink-0 text-ink-3 num">{time(e.at)}</span>
                  <span className={cx('min-w-0 break-words',
                    /failed|error|rejected/.test(e.type) ? 'text-bad-ink' : /decision|status/.test(e.type) ? 'font-semibold text-ink' : 'text-ink-2')}>
                    {e.message}
                  </span>
                </div>
              ))}
              {!done && <div className="py-1 text-accent-ink animate-soft-pulse">waiting for the next stage…</div>}
            </div>
          </Card>
        </div>
      </div>
    </>
  )
}
