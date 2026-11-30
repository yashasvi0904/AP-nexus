import { useQueries, useQuery } from '@tanstack/react-query'
import { AlertTriangle, CheckCircle2, FileUp, History, Play, PlayCircle, Trash2, UploadCloud, XCircle } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { isTerminal } from '../components/StageTimeline'
import { Badge, Button, Card, Empty, ErrorState, JobBadge, Loading, PageHeader, StatusBadge, cx, useToast } from '../components/ui'
import { useAction } from '../lib/actions'
import { ApiError, api } from '../lib/api'
import { bytes } from '../lib/format'
import { useSession } from '../lib/session'
import type { Job, JobSnapshot, Sample } from '../lib/types'

interface Tracked { key: string; filename: string; jobId: string | null; accepted: boolean; reason?: string | null; action?: string | null; code?: string | null; warnings?: string[]; at: number }
interface UploadResult { filename: string; accepted: boolean; document: { validation_code: string | null; validation_reason: string | null; corrective_action: string | null }; job: Job; warnings: string[] }
const STORE = 'apn.tracker'
const JOB_DONE = ['completed', 'completed_with_errors', 'failed', 'rejected']
const EXPECT_TONE: Record<string, 'good' | 'warn' | 'bad' | 'neutral'> = { APPROVED: 'good', PENDING: 'warn', REJECTED: 'bad' }

function loadTracked(): Tracked[] {
  try { return JSON.parse(sessionStorage.getItem(STORE) ?? '[]') } catch { return [] }
}

export default function Process() {
  const nav = useNavigate()
  const toast = useToast()
  const { can } = useSession()
  const [tracked, setTracked] = useState<Tracked[]>(loadTracked)
  const [drag, setDrag] = useState(false)
  const [busy, setBusy] = useState(false)
  const [selected, setSelected] = useState<string[]>([])
  const input = useRef<HTMLInputElement>(null)
  useEffect(() => { sessionStorage.setItem(STORE, JSON.stringify(tracked.slice(0, 40))) }, [tracked])

  const add = useCallback((items: Tracked[]) => setTracked((t) => [...items, ...t]), [])

  const uploadFiles = async (files: File[]) => {
    if (!files.length) return
    setBusy(true)
    try {
      if (files.length === 1) {
        const fd = new FormData()
        fd.append('file', files[0])
        const r = await api.upload<UploadResult>('/invoices/upload', fd)
        add([toTracked(r)])
        if (r.accepted) nav(`/runs/${r.job.id}`)
        else toast({ tone: 'bad', title: `${r.filename} was rejected as an upload`, body: r.document.validation_reason ?? undefined })
      } else {
        const fd = new FormData()
        files.forEach((f) => fd.append('files', f))
        const r = await api.upload<{ total: number; accepted: number; rejected: number; results: UploadResult[] }>('/invoices/bulk-upload', fd)
        add(r.results.map(toTracked))
        toast({ tone: r.rejected ? 'warn' : 'good', title: `${r.accepted} of ${r.total} file(s) accepted for processing`, body: r.rejected ? `${r.rejected} rejected as uploads — see the reasons below` : undefined })
      }
    } catch (e) {
      toast({ tone: 'bad', title: 'Upload failed', body: e instanceof ApiError ? e.message : String(e) })
    } finally { setBusy(false) }
  }

  const samples = useQuery({ queryKey: ['samples'], queryFn: () => api.get<{ items: Sample[] }>('/demo/samples').then((r) => r.items), retry: false })
  const runSample = async (file: string, watch: boolean) => {
    const r = await api.post<{ accepted: boolean; job_id: string; validation_reason: string | null; corrective_action: string | null; validation_code: string | null; warnings: string[] }>(`/demo/samples/${encodeURIComponent(file)}`)
    add([{ key: `${r.job_id}`, filename: file, jobId: r.job_id, accepted: r.accepted, reason: r.validation_reason, action: r.corrective_action, code: r.validation_code, warnings: r.warnings ?? [], at: Date.now() }])
    if (watch) nav(`/runs/${r.job_id}`)
    return r
  }
  const runSelected = async () => {
    setBusy(true)
    try {
      for (const f of selected) await runSample(f, false)
      toast({ tone: 'good', title: `${selected.length} sample(s) submitted`, body: 'Each is processed independently — progress below.' })
      setSelected([])
    } catch (e) { toast({ tone: 'bad', title: 'Could not submit', body: e instanceof Error ? e.message : String(e) }) } finally { setBusy(false) }
  }
  const seed = useAction(() => api.post<{ status?: string }>('/demo/seed-history'), { success: 'EC-4 history ready: invoices 1 and 2 of PO-2026-0501 processed' })

  return (
    <>
      <PageHeader title="Upload & process" subtitle="Accepted formats: PDF (digital or scanned), JPG, PNG. Each file is validated before any processing; a rejected upload never creates an invoice or a financial decision."
        actions={<Link to="/runs"><Button icon={<History className="size-4" />}>Run history</Button></Link>} />

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <div className="space-y-5">
          <Card title="Upload invoices">
            {can('upload') ? (
              <div
                onDragOver={(e) => { e.preventDefault(); setDrag(true) }} onDragLeave={() => setDrag(false)}
                onDrop={(e) => { e.preventDefault(); setDrag(false); uploadFiles(Array.from(e.dataTransfer.files)) }}
                className={cx('flex flex-col items-center justify-center rounded-xl border-2 border-dashed px-6 py-12 text-center transition',
                  drag ? 'border-accent bg-accent-soft' : 'border-line-strong bg-surface-2')}>
                <UploadCloud className={cx('mb-3 size-10', drag ? 'text-accent' : 'text-ink-3')} />
                <p className="text-[15px] font-medium text-ink">Drop invoice files here</p>
                <p className="mt-1 text-[13px] text-ink-3">One file opens the live run view. Several files are processed in parallel, each tracked separately.</p>
                <input ref={input} type="file" multiple accept=".pdf,.jpg,.jpeg,.png,application/pdf,image/*" className="hidden"
                  onChange={(e) => { uploadFiles(Array.from(e.target.files ?? [])); e.target.value = '' }} />
                <Button className="mt-4" variant="primary" loading={busy} icon={<FileUp className="size-4" />} onClick={() => input.current?.click()}>Choose files</Button>
              </div>
            ) : (
              <p className="text-[13.5px] text-ink-2">Your role can view processing results but not upload invoices.</p>
            )}
          </Card>

          <Card title="Processing tracker" subtitle="Files submitted from this browser session"
            actions={tracked.length > 0 && <Button size="sm" variant="ghost" icon={<Trash2 className="size-3.5" />} onClick={() => setTracked([])}>Clear</Button>} padded={false}>
            {tracked.length === 0 ? <Empty icon={<UploadCloud className="size-5" />} title="Nothing submitted yet" body="Upload files or run demo samples — each one appears here with its own progress." />
              : <TrackerList items={tracked} />}
          </Card>
        </div>

        <Card title="Demo invoice set" subtitle="Synthetic invoices covering the happy paths and all eight edge cases — submitted through the same ingestion and pipeline as an upload"
          actions={can('upload') && selected.length > 0 && <Button size="sm" variant="primary" loading={busy} icon={<Play className="size-3.5" />} onClick={runSelected}>Run {selected.length} selected</Button>} padded={false}>
          {samples.isLoading && <div className="p-5"><Loading rows={6} /></div>}
          {samples.error && <div className="p-5"><ErrorState error={samples.error} /></div>}
          {samples.data && (
            <ul className="divide-y divide-line">
              {samples.data.map((s) => (
                <li key={s.file} className="flex items-start gap-3 px-5 py-3 hover:bg-surface-2">
                  {can('upload') && <input type="checkbox" className="mt-1 size-4 accent-[var(--accent)]" checked={selected.includes(s.file)}
                    onChange={(e) => setSelected((x) => e.target.checked ? [...x, s.file] : x.filter((y) => y !== s.file))} aria-label={`Select ${s.file}`} />}
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-[13.5px] font-medium text-ink">{s.file}</p>
                    <p className="mt-0.5 text-[12.5px] text-ink-2">{s.scenario}</p>
                    <div className="mt-1.5 flex flex-wrap items-center gap-2">
                      <Badge tone={EXPECT_TONE[s.expected_status?.split(' ')[0] ?? ''] ?? 'neutral'}>expected: {s.expected_status?.toLowerCase().replace(/_/g, ' ')}</Badge>
                      <span className="text-[12px] text-ink-3">{bytes(s.size)}</span>
                    </div>
                  </div>
                  {can('upload') && <Button size="sm" icon={<PlayCircle className="size-3.5" />} onClick={() => runSample(s.file, true).catch((e) => toast({ tone: 'bad', title: 'Could not submit', body: String(e.message ?? e) }))}>Run & watch</Button>}
                </li>
              ))}
            </ul>
          )}
          {can('admin') && (
            <div className="border-t border-line px-5 py-3 text-[12.5px] text-ink-2">
              <p className="mb-2">EC-4 (cumulative billing) needs invoices 1 and 2 of PO-2026-0501 processed first.</p>
              <Button size="sm" loading={seed.isPending} onClick={() => seed.mutate(undefined)}>Seed EC-4 history</Button>
            </div>
          )}
        </Card>
      </div>
    </>
  )
}

function toTracked(r: UploadResult): Tracked {
  return { key: r.job.id, filename: r.filename, jobId: r.job.id, accepted: r.accepted, reason: r.document.validation_reason,
    action: r.document.corrective_action, code: r.document.validation_code, warnings: r.warnings ?? [], at: Date.now() }
}

function TrackerList({ items }: { items: Tracked[] }) {
  const snaps = useQueries({
    queries: items.map((t) => ({
      queryKey: ['snapshot', t.jobId],
      queryFn: () => api.get<JobSnapshot>(`/jobs/${t.jobId}/snapshot`),
      enabled: !!t.jobId,
      refetchInterval: (q: { state: { data?: JobSnapshot } }) => (q.state.data && JOB_DONE.includes(q.state.data.job.status) ? false : 1000),
    })),
  })
  return (
    <ul className="divide-y divide-line">
      {items.map((t, n) => {
        const s = snaps[n]?.data
        const stages = s?.job.stages ?? []
        const doneCount = stages.filter((x) => isTerminal(x.status)).length
        const finished = !!s && JOB_DONE.includes(s.job.status)
        return (
          <li key={t.key} className="px-5 py-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="flex min-w-0 items-center gap-2 text-[13.5px] font-medium text-ink">
                {t.accepted ? <CheckCircle2 className="size-4 shrink-0 text-good" /> : <XCircle className="size-4 shrink-0 text-bad" />}
                <span className="truncate">{t.filename}</span>
              </p>
              <div className="flex items-center gap-2">
                {s && <JobBadge status={s.job.status} />}
                {t.jobId && <Link to={`/runs/${t.jobId}`} className="text-[12.5px] font-medium text-accent-ink hover:underline">{finished ? 'View run' : 'Watch live'}</Link>}
              </div>
            </div>
            {!t.accepted && (
              <p className="mt-1 text-[12.5px] text-bad-ink">{t.reason}{t.action && <span className="text-ink-2"> — {t.action}</span>}</p>
            )}
            {t.accepted && (t.warnings ?? []).map((w, i) => (
              <p key={i} className="mt-1 flex gap-1.5 text-[12.5px] text-warn-ink"><AlertTriangle className="mt-0.5 size-3.5 shrink-0" />{w}</p>
            ))}
            {t.accepted && s && (
              <>
                <div className="mt-2 flex gap-[2px]" aria-label={`${doneCount} of ${stages.length} stages`}>
                  {stages.map((x) => (
                    <span key={x.key} title={`${x.label}: ${x.status}`} className={cx('h-1.5 flex-1 rounded-full',
                      x.status === 'passed' ? 'bg-good' : x.status === 'warning' ? 'bg-warn' : x.status === 'failed' ? 'bg-bad' : x.status === 'running' ? 'bg-accent animate-soft-pulse' : x.status === 'skipped' ? 'bg-line-strong' : 'bg-surface-3')} />
                  ))}
                </div>
                <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[12px] text-ink-3">
                  {!finished && <span className="num">{doneCount}/{stages.length} stages · {s.job.current_stage ? `now: ${stages.find((x) => x.key === s.job.current_stage)?.label}` : 'queued'}</span>}
                  {s.invoices.length > 1 && <span>{s.invoices.length} invoices in this file:</span>}
                  {s.invoices.map((inv, k) => (
                    <Link key={inv.id} to={`/invoices/${inv.id}`} className="inline-flex items-center gap-1">
                      {s.invoices.length > 1 && <span className="text-ink-2">#{k + 1}</span>}
                      {inv.status === 'PROCESSING'
                        ? <span className="num text-accent-ink">{inv.pipeline.filter((p) => isTerminal(p.status)).length}/{inv.pipeline.length}</span>
                        : <StatusBadge status={inv.status} />}
                    </Link>
                  ))}
                </div>
              </>
            )}
          </li>
        )
      })}
    </ul>
  )
}
