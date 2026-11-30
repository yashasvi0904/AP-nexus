import { useQuery } from '@tanstack/react-query'
import { PauseCircle, ShieldAlert, Wallet } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { StatTile } from '../components/charts'
import { Card, Empty, ErrorState, Loading, PageHeader, StatusBadge, Table, Td, Th, cx } from '../components/ui'
import { api } from '../lib/api'
import { date, dateTime, inr } from '../lib/format'
import type { PaymentQueue } from '../lib/types'

export default function Payments() {
  const nav = useNavigate()
  const q = useQuery({ queryKey: ['payments'], queryFn: () => api.get<PaymentQueue>('/payments/queue'), refetchInterval: 15000 })
  return (
    <>
      <PageHeader title="Payment queue" subtitle="Approved invoices awaiting payment, by due date. AP Nexus never executes payments — this is the hand-off list for treasury." />
      {q.isLoading && <Card><Loading rows={5} /></Card>}
      {q.error && <ErrorState error={q.error} onRetry={() => q.refetch()} />}
      {q.data && (
        <>
          <div className="mb-5 grid grid-cols-1 gap-4 sm:grid-cols-3">
            <StatTile tone="good" label="Approved, awaiting payment" value={q.data.count} sub={`${inr(q.data.total)} total`} icon={<Wallet className="size-4 text-good" />} />
            <StatTile tone="hold" label="On payment hold" value={q.data.on_hold} sub={`${inr(q.data.total_on_hold)} — do not pay`} icon={<PauseCircle className="size-4 text-hold" />} />
            <div className="flex gap-3 rounded-xl border border-line bg-surface px-5 py-4 text-[12.5px] text-ink-2">
              <ShieldAlert className="size-5 shrink-0 text-ink-3" />
              <p>A <span className="font-semibold text-hold-ink">payment hold</span> means an exception-memory record this approval relied on was revoked after approval. The approval is not silently reversed — a remediation task is open in the review center.</p>
            </div>
          </div>
          <Card padded={false}>
            {q.data.items.length === 0 ? <Empty icon={<Wallet className="size-5" />} title="No approved invoices awaiting payment" /> : (
              <Table>
                <thead><tr><Th>Due</Th><Th>Invoice</Th><Th>Vendor</Th><Th right>Amount</Th><Th>Status</Th><Th>Approved by</Th></tr></thead>
                <tbody>
                  {q.data.items.map((i) => (
                    <tr key={i.id} className={cx('cursor-pointer hover:bg-surface-2', i.hold && 'bg-hold-soft/40')} onClick={() => nav(`/invoices/${i.id}`)}>
                      <Td className="whitespace-nowrap font-medium">{date(i.due_date)}</Td>
                      <Td><p className="font-medium">{i.invoice_number ?? i.public_id}</p><p className="text-[12px] text-ink-3">{i.public_id}</p></Td>
                      <Td className="max-w-[240px]">{i.vendor}</Td>
                      <Td right className="font-medium">{inr(i.grand_total)}</Td>
                      <Td>
                        <StatusBadge status="APPROVED" hold={i.hold} />
                        {i.hold && i.hold_reason && <p className="mt-1 max-w-[320px] text-[12px] text-hold-ink">{i.hold_reason}</p>}
                      </Td>
                      <Td className="text-ink-2"><p>{i.approved_by}</p><p className="text-[12px] text-ink-3">{dateTime(i.approved_at)}</p></Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
            <p className="border-t border-line px-5 py-3 text-[12px] text-ink-3">{q.data.note}</p>
          </Card>
        </>
      )}
    </>
  )
}
