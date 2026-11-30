import { useQuery } from '@tanstack/react-query'
import { Activity } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { Card, Empty, ErrorState, JobBadge, Loading, PageHeader, StatusBadge, Table, Td, Th } from '../components/ui'
import { api } from '../lib/api'
import { dateTime, duration, inr } from '../lib/format'
import type { RunItem } from '../lib/types'

export default function Runs() {
  const nav = useNavigate()
  const q = useQuery({ queryKey: ['runs', 100], queryFn: () => api.get<{ items: RunItem[] }>('/jobs?limit=100'), refetchInterval: 5000 })
  return (
    <>
      <PageHeader title="Run history" subtitle="Every processing run — open one to see each stage, its evidence summary and the live event log (replayable)." />
      <Card padded={false}>
        {q.isLoading && <div className="p-5"><Loading rows={6} /></div>}
        {q.error && <div className="p-5"><ErrorState error={q.error} onRetry={() => q.refetch()} /></div>}
        {q.data && q.data.items.length === 0 && <Empty icon={<Activity className="size-5" />} title="No processing runs yet" />}
        {q.data && q.data.items.length > 0 && (
          <Table>
            <thead><tr><Th>Started</Th><Th>Document</Th><Th>Run status</Th><Th>Invoices & decisions</Th><Th right>Duration</Th><Th>By</Th></tr></thead>
            <tbody>
              {q.data.items.map((r) => (
                <tr key={r.id} className="cursor-pointer hover:bg-surface-2" onClick={() => nav(`/runs/${r.id}`)}>
                  <Td className="whitespace-nowrap text-ink-2">{dateTime(r.created_at)}</Td>
                  <Td>
                    <p className="max-w-[300px] truncate font-medium">{r.document?.filename}</p>
                    <p className="text-[12px] text-ink-3">{r.document?.type?.toUpperCase()} · {r.document?.pages ?? '?'} page(s){r.current_stage && r.status === 'running' ? ` · at ${r.current_stage}` : ''}</p>
                  </Td>
                  <Td><JobBadge status={r.status} /></Td>
                  <Td>
                    {r.invoices.length === 0 && r.document?.validation_status === 'rejected' && <span className="text-[12.5px] text-bad-ink">{r.document.validation_reason}</span>}
                    <div className="space-y-1">
                      {r.invoices.map((i) => (
                        <div key={i.id} className="flex flex-wrap items-center gap-2 text-[12.5px]">
                          <StatusBadge status={i.status} />
                          <span className="text-ink-2">{i.invoice_number ?? i.public_id}</span>
                          <span className="text-ink-3 num">{inr(i.grand_total)}</span>
                        </div>
                      ))}
                    </div>
                  </Td>
                  <Td right>{duration(r.duration_ms)}</Td>
                  <Td className="text-ink-2">{r.document?.uploaded_by}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
    </>
  )
}
