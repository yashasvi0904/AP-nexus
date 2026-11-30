import { useQuery } from '@tanstack/react-query'
import { ClipboardCheck, PauseCircle, ServerCrash } from 'lucide-react'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Badge, Card, CodeChip, Empty, ErrorState, Loading, PageHeader, Select, StatusBadge, Table, Tabs, Td, Th, cx } from '../components/ui'
import { api } from '../lib/api'
import { ago, inr } from '../lib/format'
import { useSession } from '../lib/session'
import { sortTasks } from '../lib/tasks'
import type { ReviewTask } from '../lib/types'

type View = 'active' | 'open' | 'in_progress' | 'resolved' | 'all'
const PRIORITY_TONE: Record<number, 'serious' | 'warn' | 'neutral'> = { 1: 'serious', 2: 'warn', 3: 'neutral' }

export default function Reviews() {
  const nav = useNavigate()
  const { user } = useSession()
  const [view, setView] = useState<View>('active')
  const [mine, setMine] = useState('')
  const q = useQuery({
    queryKey: ['reviews', view, mine],
    queryFn: () => api.get<{ items: ReviewTask[] }>(`/reviews?status=${view}${mine ? `&assigned_to=${encodeURIComponent(mine)}` : ''}`).then((r) => r.items),
    refetchInterval: 10000,
  })
  // The server already orders by numeric priority rank, then age; keep that order stable here.
  const tasks = sortTasks(q.data ?? [])

  return (
    <>
      <PageHeader title="Review center" subtitle="Invoices the system could not decide alone. Each task says why, what must happen, and who has the authority to approve it." />
      <Card padded={false}>
        <div className="flex flex-wrap items-center justify-between gap-3 px-5 pt-2">
          <Tabs<View> value={view} onChange={setView} tabs={[
            { key: 'active', label: 'Active' }, { key: 'open', label: 'Open' }, { key: 'in_progress', label: 'Awaiting vendor' },
            { key: 'resolved', label: 'Resolved' }, { key: 'all', label: 'All' },
          ]} />
          <Select className="w-auto" value={mine} onChange={(e) => setMine(e.target.value)} aria-label="Assignee">
            <option value="">All assignees</option>
            {user && <option value={user.username}>Assigned to me ({user.username})</option>}
          </Select>
        </div>
        {q.isLoading && <div className="p-5"><Loading rows={6} /></div>}
        {q.error && <div className="p-5"><ErrorState error={q.error} onRetry={() => q.refetch()} /></div>}
        {q.data && tasks.length === 0 && <Empty icon={<ClipboardCheck className="size-5" />} title="Nothing to review" body="Tasks appear here when an invoice is PENDING, or when an approval's basis is revoked later." />}
        {tasks.length > 0 && (
          <Table>
            <thead><tr><Th>Priority</Th><Th>Task</Th><Th>Invoice</Th><Th right>Amount</Th><Th>Why</Th><Th>Next step</Th><Th>Assignee</Th><Th>Age</Th></tr></thead>
            <tbody>
              {tasks.map((t) => {
                const hold = t.task_type === 'MEMORY_REVOKED_AFTER_FINAL'
                const err = t.reason_codes.includes('PROCESSING_ERROR') || t.reason_codes.includes('PIPELINE_INCOMPLETE')
                return (
                  <tr key={t.id} className={cx('cursor-pointer hover:bg-surface-2', hold && 'bg-hold-soft/40')} onClick={() => t.invoice && nav(`/invoices/${t.invoice.id}`)}>
                    <Td><Badge tone={PRIORITY_TONE[t.priority_rank] ?? 'neutral'} title={`priority rank ${t.priority_rank} (1 = most urgent)`}>P{t.priority_rank} · {t.priority}</Badge></Td>
                    <Td className="max-w-[280px]">
                      <p className="flex items-center gap-1.5 font-medium text-ink">
                        {hold && <PauseCircle className="size-4 shrink-0 text-hold" />}
                        {err && <ServerCrash className="size-4 shrink-0 text-bad" />}
                        <span className="line-clamp-2">{t.title}</span>
                      </p>
                      <p className="text-[12px] text-ink-3">#{t.id} · {t.status.replace('_', ' ')}{hold ? ' · payment hold' : ''}</p>
                    </Td>
                    <Td>{t.invoice && <><p className="font-medium">{t.invoice.invoice_number ?? t.invoice.public_id}</p><p className="text-[12px] text-ink-3">{t.invoice.vendor}</p><div className="mt-1"><StatusBadge status={t.invoice.status} hold={hold && t.status !== 'resolved'} /></div></>}</Td>
                    <Td right className="whitespace-nowrap font-medium">{inr(t.invoice?.grand_total)}</Td>
                    <Td><div className="flex max-w-[240px] flex-wrap gap-1">{t.reason_codes.map((c) => c === 'MEMORY_REVOKED_AFTER_FINAL' ? <Badge key={c} tone="hold">memory revoked after decision</Badge> : <CodeChip key={c} code={c} />)}</div></Td>
                    <Td className="max-w-[240px] text-[12.5px] text-ink-2"><ul className="list-disc space-y-0.5 pl-4">{t.required_actions.slice(0, 3).map((a) => <li key={a}>{a}</li>)}</ul></Td>
                    <Td className="whitespace-nowrap text-ink-2">{t.assigned_to ?? '—'}</Td>
                    <Td className="whitespace-nowrap text-ink-3">{ago(t.created_at)}</Td>
                  </tr>
                )
              })}
            </tbody>
          </Table>
        )}
      </Card>
    </>
  )
}
