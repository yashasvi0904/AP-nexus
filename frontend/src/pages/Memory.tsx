import { useQuery } from '@tanstack/react-query'
import { Ban, BrainCircuit, PauseCircle, ShieldCheck, ShieldX } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Badge, Button, Card, Empty, ErrorState, Field, KV, Loading, Modal, PageHeader, Table, Tabs, Td, Textarea, Th, cx } from '../components/ui'
import { useAction } from '../lib/actions'
import { api } from '../lib/api'
import { date, dateTime, humanize, inr, num } from '../lib/format'
import { useSession } from '../lib/session'
import type { MemoryPolicy, MemoryRecord, MemoryUsage, PaymentQueue, Vendor } from '../lib/types'

type View = 'active' | 'expired' | 'revoked' | 'all'
const today = () => new Date().toISOString().slice(0, 10)
const isExpired = (r: MemoryRecord) => !!r.valid_to && r.valid_to < today()
const stateOf = (r: MemoryRecord) => (r.status === 'revoked' ? 'revoked' : isExpired(r) ? 'expired' : 'active')

export default function Memory() {
  const [view, setView] = useState<View>('active')
  const [open, setOpen] = useState<MemoryRecord | null>(null)
  const recs = useQuery({ queryKey: ['exceptions'], queryFn: () => api.get<MemoryRecord[]>('/exceptions') })
  const policy = useQuery({ queryKey: ['memory-policy'], queryFn: () => api.get<MemoryPolicy>('/exceptions/policy') })
  const vendors = useQuery({ queryKey: ['vendors'], queryFn: () => api.get<Vendor[]>('/vendors'), staleTime: 60000 })
  const payments = useQuery({ queryKey: ['payments'], queryFn: () => api.get<PaymentQueue>('/payments/queue') })
  const vName = (id: number) => vendors.data?.find((v) => v.id === id)?.legal_name ?? `vendor #${id}`
  const all = recs.data ?? []
  const shown = all.filter((r) => view === 'all' || stateOf(r) === view)
  const holds = (payments.data?.items ?? []).filter((p) => p.hold)

  return (
    <>
      <PageHeader title="Exception memory" subtitle="Past human resolutions the system may reuse — only for price variances, only within each record's exact scope, caps and validity. Revoking a record re-opens non-final invoices and puts approved ones on payment hold." />
      <div className="grid gap-5 2xl:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        <Card padded={false}>
          <div className="px-5 pt-2">
            <Tabs<View> value={view} onChange={setView} tabs={[
              { key: 'active', label: 'In force', count: all.filter((r) => stateOf(r) === 'active').length },
              { key: 'expired', label: 'Expired', count: all.filter((r) => stateOf(r) === 'expired').length },
              { key: 'revoked', label: 'Revoked', count: all.filter((r) => stateOf(r) === 'revoked').length },
              { key: 'all', label: 'All', count: all.length },
            ]} />
          </div>
          {recs.isLoading && <div className="p-5"><Loading rows={5} /></div>}
          {recs.error && <div className="p-5"><ErrorState error={recs.error} /></div>}
          {recs.data && shown.length === 0 && <Empty icon={<BrainCircuit className="size-5" />} title={view === 'revoked' ? 'No revoked records' : view === 'expired' ? 'No expired records' : 'No records in force'} />}
          {shown.length > 0 && (
            <Table>
              <thead><tr><Th>Record</Th><Th>Vendor · item</Th><Th right>PO price → ceiling</Th><Th>Validity</Th><Th>Use</Th><Th>Status</Th></tr></thead>
              <tbody>
                {shown.map((r) => {
                  const u = r.utilisation ?? {}
                  return (
                    <tr key={r.id} className={cx('cursor-pointer hover:bg-surface-2', r.status === 'revoked' && 'opacity-80')} onClick={() => setOpen(r)}>
                      <Td><p className="whitespace-nowrap font-mono font-medium">{r.label}</p><p className="text-[12px] text-ink-3">{humanize(r.exception_type)} · {r.origin}</p></Td>
                      <Td className="max-w-[260px]"><p>{vName(r.vendor_id)}</p><p className="text-[12px] text-ink-3">{r.item_code ?? r.hsn_sac} · {r.item_description}</p></Td>
                      <Td right className="whitespace-nowrap">{inr(String(r.original_values.po_unit_price ?? ''))} → <span className="font-medium">{inr(String(r.scope.max_unit_price ?? r.approved_values.unit_price ?? ''))}</span></Td>
                      <Td className="whitespace-nowrap text-ink-2">{date(r.valid_from)} – {r.valid_to ? date(r.valid_to) : 'open-ended'}</Td>
                      <Td className="text-[12.5px]">
                        <p className="num">{String(u.invoices ?? r.times_used)} invoice(s)</p>
                        {u.max_quantity ? <p className="text-ink-3 num">qty {num(String(u.covered_quantity))}/{num(String(u.max_quantity))}</p> : null}
                        {!r.reusable && <Badge tone="neutral">one-off</Badge>}
                      </Td>
                      <Td>{stateOf(r) === 'revoked' ? <Badge tone="bad" icon={<Ban className="size-3" />}>revoked</Badge>
                        : stateOf(r) === 'expired' ? <Badge tone="neutral" title="Outside its validity window — never reused">expired</Badge>
                        : <Badge tone="good" icon={<ShieldCheck className="size-3" />}>in force</Badge>}</Td>
                    </tr>
                  )
                })}
              </tbody>
            </Table>
          )}
        </Card>

        <div className="grid gap-5 lg:grid-cols-2 2xl:grid-cols-1 2xl:content-start">
          {holds.length > 0 && (
            <Card title={<span className="flex items-center gap-2 text-hold-ink"><PauseCircle className="size-4" />Payment holds from revocations</span>} subtitle="Approved invoices whose approval relied on a record revoked afterwards">
              <ul className="space-y-2">
                {holds.map((h) => (
                  <li key={h.id} className="rounded-lg border border-hold/30 bg-hold-soft px-3 py-2 text-[13px]">
                    <Link to={`/invoices/${h.id}`} className="font-medium text-hold-ink hover:underline">{h.invoice_number ?? h.public_id}</Link>
                    <span className="text-ink-2"> · {h.vendor} · {inr(h.grand_total)}</span>
                    <p className="mt-0.5 text-[12px] text-ink-2">{h.hold_reason}</p>
                  </li>
                ))}
              </ul>
            </Card>
          )}
          <Card title="Guardrails" subtitle="Enforced in code on every reuse, whatever the configuration">
            {policy.isLoading && <Loading />}
            {policy.data && (
              <>
                <div className="mb-3 flex flex-wrap gap-2">
                  <Badge tone={policy.data.enabled ? 'good' : 'neutral'}>{policy.data.enabled ? 'memory enabled' : 'memory disabled'}</Badge>
                  <Badge tone={policy.data.auto_apply ? 'accent' : 'neutral'}>{policy.data.auto_apply ? 'auto-apply on' : 'suggest only'}</Badge>
                  <Badge>default validity {policy.data.default_validity_days} days</Badge>
                </div>
                <ul className="space-y-2 text-[13px] text-ink-2">
                  {(policy.data.guardrails as string[]).map((g, i) => <li key={i} className="flex gap-2"><ShieldCheck className="mt-0.5 size-4 shrink-0 text-good" />{g}</li>)}
                </ul>
                <p className="mt-4 text-[12px] font-semibold uppercase tracking-wide text-ink-3">Never resolvable by memory</p>
                <div className="mt-1.5 flex flex-wrap gap-1.5">{policy.data.never_eligible.map((c) => <Badge key={c} tone="bad" icon={<ShieldX className="size-3" />}>{humanize(c)}</Badge>)}</div>
              </>
            )}
          </Card>
        </div>
      </div>
      {open && <MemoryDrawer record={open} vendor={vName(open.vendor_id)} onClose={() => setOpen(null)} />}
    </>
  )
}

function MemoryDrawer({ record, vendor, onClose }: { record: MemoryRecord; vendor: string; onClose: () => void }) {
  const { can } = useSession()
  const [revoking, setRevoking] = useState(false)
  const [reason, setReason] = useState('')
  const usage = useQuery({ queryKey: ['memory-usage', record.id], queryFn: () => api.get<MemoryUsage>(`/exceptions/${record.id}/usage`) })
  const revoke = useAction(() => api.post<{ reopened_invoices: string[]; flagged_final_invoices: string[] }>(`/exceptions/${record.id}/revoke`, { reason }), {
    success: `${record.label} revoked`,
    successBody: (r) => `Re-opened: ${r.reopened_invoices.join(', ') || 'none'} · payment hold on approved: ${r.flagged_final_invoices.join(', ') || 'none'}`,
    onSuccess: onClose,
  })
  const u = usage.data
  return (
    <Modal wide open onClose={onClose} title={<span className="font-mono">{record.label}</span>} subtitle={`${humanize(record.exception_type)} · ${vendor} · ${record.item_description ?? ''}`}
      footer={record.status !== 'revoked' && can('memory_write') ? (revoking
        ? <><Button onClick={() => setRevoking(false)}>Cancel</Button><Button variant="danger" loading={revoke.isPending} disabled={reason.trim().length < 5} onClick={() => revoke.mutate(undefined)}>Revoke record</Button></>
        : <Button variant="danger" icon={<Ban className="size-4" />} onClick={() => setRevoking(true)}>Revoke…</Button>) : undefined}>
      {revoking && (
        <div className="mb-4 rounded-lg border border-bad/30 bg-bad-soft p-3">
          <p className="mb-2 text-[13px] text-bad-ink">Revoking re-opens every non-final invoice that relied on this record, and puts approved ones on payment hold with a remediation task. It cannot be undone.</p>
          <Field label="Reason"><Textarea rows={2} value={reason} onChange={(e) => setReason(e.target.value)} autoFocus /></Field>
        </div>
      )}
      {record.status === 'revoked' && (
        <p className="mb-4 rounded-lg border border-bad/30 bg-bad-soft px-3 py-2 text-[13px] text-bad-ink">Revoked by {record.revoked_by} on {dateTime(record.revoked_at)}: {record.revoke_reason}</p>
      )}
      <KV cols={3} items={[
        ['Resolution', record.resolution], ['Reviewer', record.reviewer], ['Approved', dateTime(record.approved_at)],
        ['PO price', inr(String(record.original_values.po_unit_price ?? ''))], ['Ceiling', inr(String(record.scope.max_unit_price ?? record.approved_values.unit_price ?? ''))],
        ['Contract ref.', record.contract_reference ?? '—'], ['Valid', `${date(record.valid_from)} – ${record.valid_to ? date(record.valid_to) : 'open-ended'}`],
        ['Reusable', record.reusable ? 'yes (opted in)' : 'no — one-off'], ['Restricted to PO', String(record.scope.po_number_only ?? 'no')],
      ]} />
      <p className="mt-3 rounded-md bg-surface-2 px-3 py-2 text-[13px] text-ink-2">“{record.reason}”</p>
      {usage.isLoading && <div className="mt-4"><Loading /></div>}
      {u && (
        <>
          <p className="mb-2 mt-5 text-[12px] font-semibold uppercase tracking-wide text-ink-3">Usage ledger</p>
          {u.ledger.length === 0 ? <p className="text-[13px] text-ink-3">Never applied.</p> : (
            <Table>
              <thead><tr><Th>Invoice</Th><Th right>Qty</Th><Th right>Price / PO price</Th><Th right>Variance covered</Th><Th>Status</Th></tr></thead>
              <tbody>{u.ledger.map((l, i) => (
                <tr key={i}><Td><Link to={`/invoices/${l.invoice_id}`} className="text-accent-ink hover:underline" onClick={onClose}>{l.invoice}</Link></Td><Td right>{num(l.quantity)}</Td>
                  <Td right>{inr(l.unit_price)} / {inr(l.po_unit_price)}</Td><Td right>{inr(l.variance_value)}</Td>
                  <Td><Badge tone={l.status === 'active' ? 'good' : l.status === 'final_flagged' ? 'hold' : 'neutral'}>{l.status.replace('_', ' ')}</Badge>{l.note && <p className="mt-0.5 text-[11.5px] text-ink-3">{l.note}</p>}</Td></tr>
              ))}</tbody>
            </Table>
          )}
          <p className="mt-3 text-[12.5px] text-ink-3 num">Caps: quantity {String(u.utilisation.max_quantity ?? 'none')} (remaining {String(u.utilisation.quantity_remaining ?? '—')}) · variance value {String(u.utilisation.max_variance_value ?? 'none')} (remaining {String(u.utilisation.value_remaining ?? '—')})</p>
          {u.history.length > 0 && (
            <>
              <p className="mb-2 mt-5 text-[12px] font-semibold uppercase tracking-wide text-ink-3">History</p>
              <ul className="space-y-1 text-[12.5px] text-ink-2">{u.history.map((h, i) => <li key={i}><span className="text-ink-3">{dateTime(h.at)}</span> · {h.message}</li>)}</ul>
            </>
          )}
        </>
      )}
    </Modal>
  )
}
