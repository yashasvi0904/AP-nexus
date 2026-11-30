import { useQuery } from '@tanstack/react-query'
import { ArrowRight, Boxes, GitCompareArrows, PackageCheck } from 'lucide-react'
import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { date, inr, num } from '../lib/format'
import type { Check, Reconciliation } from '../lib/types'
import { Badge, Card, CodeChip, Empty, ErrorState, KV, Loading, Table, Td, Th, cx } from './ui'

const MATCH_TONE: Record<string, 'good' | 'warn' | 'bad' | 'neutral'> = { matched: 'good', bundled: 'good', discrepancy: 'warn', partial: 'warn', unmatched: 'bad', ambiguous: 'bad' }

/** Three-way match: invoice line ↔ PO line ↔ goods received, plus cumulative PO utilisation. All numbers are
    the pipeline's stored results; the bar below only draws them to scale. */
export function ReconciliationView({ invoiceId, checks }: { invoiceId: number; checks?: Check[] }) {
  const q = useQuery({ queryKey: ['recon', invoiceId], queryFn: () => api.get<Reconciliation>(`/invoices/${invoiceId}/reconciliation`) })
  if (q.isLoading) return <Loading rows={6} />
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} />
  const d = q.data!
  if (!d.reconciliation) return <Empty icon={<GitCompareArrows className="size-5" />} title="No PO match for this invoice" body={d.reason ?? 'The invoice stopped before PO matching (see the decision for why).'} />
  const r = d.reconciliation
  const po = d.po
  const matchChecks = (checks ?? []).filter((c) => (c.stage === 'po_match' || c.stage === 'grn_match') && c.finding)

  // Drawn to scale from the backend's own figures; "over the PO" is the backend's balance sign, not recomputed here.
  const total = Number(r.po_value ?? 0)
  const prev = Number(r.previously_allocated ?? 0)
  const mine = Number(r.this_invoice_at_po_price ?? 0)
  const over = Number(r.excess_over_po) > 0 // computed by the backend
  const scale = Math.max(total, prev + mine) || 1 // drawing geometry only

  return (
    <div className="space-y-5">
      <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <div>
          <KV cols={2} items={[
            ['Purchase order', po ? <span key="po" className="font-medium">{po.po_number} <Badge className="ml-1">{po.status}</Badge></span> : '—'],
            ['How the PO was found', r.po_identification ?? '—'],
            ['Match result', <Badge key="mr" tone={MATCH_TONE[r.status] ?? 'neutral'}>{r.status}</Badge>],
            ['Match type', r.match_type?.replace(/_/g, ' ') ?? '—'],
            ['Line mapping confidence', r.mapping_confidence !== null ? `${Math.round((r.mapping_confidence ?? 0) * 100)}%` : '—'],
            ['Price tolerance', po?.price_tolerance_pct ? `${po.price_tolerance_pct}% (PO-specific)` : 'company default'],
          ]} />
          {r.summary && <p className="mt-3 rounded-md bg-surface-2 px-3 py-2 text-[13px] text-ink-2">{r.summary}</p>}
        </div>
        <div>
          <p className="mb-2 text-[12px] font-semibold uppercase tracking-wide text-ink-3">Cumulative PO utilisation (taxable value at PO prices)</p>
          <div className="relative flex h-5 w-full gap-[2px] overflow-hidden rounded bg-surface-3" role="img"
            aria-label={`Previously billed ${inr(r.previously_allocated)}, this invoice ${inr(r.this_invoice_at_po_price)}, PO value ${inr(r.po_value)}`}>
            <div className="h-full bg-[var(--line-strong)]" style={{ width: `${(prev / scale) * 100}%` }} title={`Previously billed: ${inr(r.previously_allocated)}`} />
            <div className={cx('h-full rounded-r-[4px]', over ? 'bg-bad' : 'bg-series-1')} style={{ width: `${(mine / scale) * 100}%` }} title={`This invoice: ${inr(r.this_invoice_at_po_price)}`} />
            {over && <div className="absolute inset-y-0 w-[2px] bg-ink" style={{ left: `${(total / scale) * 100}%` }} title="PO value" />}
          </div>
          <ul className="mt-3 grid grid-cols-2 gap-x-4 gap-y-2 text-[12.5px]">
            <li className="flex items-center gap-2"><span className="size-2.5 rounded-sm bg-[var(--line-strong)]" />Previously billed <span className="ml-auto font-medium text-ink num">{inr(r.previously_allocated)}</span></li>
            <li className="flex items-center gap-2"><span className={cx('size-2.5 rounded-sm', over ? 'bg-bad' : 'bg-series-1')} />This invoice <span className="ml-auto font-medium text-ink num">{inr(r.this_invoice_at_po_price)}</span></li>
            <li className="flex items-center gap-2"><span className="size-2.5 rounded-sm border border-ink-3" />PO value <span className="ml-auto font-medium text-ink num">{inr(r.po_value)}</span></li>
            <li className="flex items-center gap-2"><span className="size-2.5" />{r.balance_reserved ? 'Balance after this invoice' : 'Balance (nothing reserved)'} <span className="ml-auto font-medium text-ink num">{inr(r.remaining_after)}</span></li>
          </ul>
          {over && <p className="mt-2 rounded-md bg-bad-soft px-3 py-1.5 text-[12.5px] font-medium text-bad-ink">Exceeds the PO by {inr(r.excess_over_po)} — no PO balance was reserved for this invoice</p>}
          {!over && !r.balance_reserved && <p className="mt-2 text-[12px] text-ink-3">No PO balance is held for this invoice{r.allocation_status ? ` (allocation ${r.allocation_status})` : ''}.</p>}
        </div>
      </div>

      {matchChecks.length > 0 && (
        <div className="space-y-1.5">
          {matchChecks.map((c) => (
            <div key={c.id} className={cx('flex flex-wrap items-start gap-2 rounded-md px-3 py-2 text-[13px]', c.resolved_by ? 'bg-good-soft' : 'bg-surface-2')}>
              <CodeChip code={c.finding!} />
              <span className="min-w-0 flex-1 text-ink-2">{c.message}</span>
              {c.resolved_by && <Badge tone="good">resolved by {resolvedLabel(c.resolved_by)}</Badge>}
            </div>
          ))}
        </div>
      )}

      <Card title="Line-by-line three-way match" subtitle="Invoice line → PO line(s) → quantity received across all goods receipts" padded={false}>
        <Table>
          <thead>
            <tr><Th>#</Th><Th>Invoice line</Th><Th>PO line</Th><Th right>Billed qty</Th><Th right>Ordered</Th><Th right>Received</Th><Th right>Invoice price</Th><Th right>PO price</Th><Th right>Variance</Th><Th>Result</Th></tr>
          </thead>
          <tbody>
            {r.lines.map((l) => {
              const recvd = Object.values(l.received_by_item ?? {})
              const variance = l.price_variance_pct !== null && l.price_variance_pct !== undefined ? Number(l.price_variance_pct) : null
              return (
                <tr key={l.invoice_line_no}>
                  <Td className="text-ink-3 num">{l.invoice_line_no}</Td>
                  <Td className="max-w-[240px]">
                    <p>{l.description}</p>
                    {l.aggregated && <p className="mt-0.5 text-[12px] text-ink-3"><Boxes className="mr-1 inline size-3.5" />split across {l.invoice_lines?.length} invoice lines</p>}
                    {l.invoice_lines?.some((x) => x.discount) && <p className="mt-0.5 text-[12px] text-ink-3">line discount applied: effective {l.invoice_lines.map((x) => x.effective_unit_price).join(', ')}</p>}
                  </Td>
                  <Td className="max-w-[240px] text-ink-2">
                    {l.po_lines.length ? l.po_lines.map((p) => <p key={p.po_item_id}>#{p.line_no} {p.description}{p.qty_per_unit && p.qty_per_unit !== '1' ? ` ×${p.qty_per_unit}/unit` : ''}</p>) : <span className="text-bad-ink">no PO line</span>}
                  </Td>
                  <Td right>{num(l.invoice_qty)}</Td>
                  <Td right className="text-ink-2">{l.po_lines.map((p) => num(p.po_qty)).join(' / ') || '—'}</Td>
                  <Td right className="text-ink-2">{recvd.length ? recvd.map((v) => num(v)).join(' / ') : '—'}</Td>
                  <Td right>{inr(l.invoice_price)}</Td>
                  <Td right className="text-ink-2">{inr(l.po_price)}</Td>
                  <Td right className={cx(variance !== null && variance > 0 ? 'font-medium text-warn-ink' : 'text-ink-2')}>{variance !== null ? `${variance > 0 ? '+' : ''}${l.price_variance_pct}%` : '—'}</Td>
                  <Td>
                    <Badge tone={MATCH_TONE[l.match] ?? 'neutral'}>{l.match}</Badge>
                    {l.method && <p className="mt-0.5 text-[11.5px] text-ink-3">via {l.method}</p>}
                    {l.note && <p className="mt-0.5 max-w-[200px] text-[11.5px] text-ink-3">{l.note}</p>}
                  </Td>
                </tr>
              )
            })}
          </tbody>
        </Table>
      </Card>

      {po && (
        <div className="grid gap-5 lg:grid-cols-2">
          <Card title={<span className="flex items-center gap-2"><PackageCheck className="size-4" />Goods receipts on {po.po_number}</span>} padded={false}>
            {po.receipts.length === 0 ? <Empty title="No goods receipt recorded" body="Billing before receipt stays pending until the GRN is recorded." /> : (
              <Table>
                <thead><tr><Th>GRN</Th><Th>Date</Th><Th>Status</Th><Th>Accepted by line</Th></tr></thead>
                <tbody>
                  {po.receipts.map((g) => (
                    <tr key={g.grn_number}>
                      <Td className="font-medium">{g.grn_number}</Td>
                      <Td className="text-ink-2">{date(g.receipt_date)}</Td>
                      <Td><Badge tone={g.status === 'received' ? 'good' : 'neutral'}>{g.status}</Badge></Td>
                      <Td className="text-ink-2">{g.items.map((it) => `#${po.lines.find((l) => l.po_item_id === it.po_item_id)?.line_no ?? '?'}: ${num(it.accepted)}`).join(' · ')}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
          </Card>
          <Card title="Every invoice billed against this PO" subtitle="Cumulative allocations — PO usage is measured at PO prices; a price variance does not consume PO quantity" padded={false}>
            {po.allocations.length === 0 ? <Empty title="No allocations" /> : (
              <Table>
                <thead><tr><Th>Invoice</Th><Th>Allocation</Th><Th right>Invoice taxable</Th><Th right>At PO price</Th></tr></thead>
                <tbody>
                  {po.allocations.map((a) => (
                    <tr key={a.invoice_id} className={cx(a.invoice_id === invoiceId && 'bg-accent-soft/50')}>
                      <Td><Link to={`/invoices/${a.invoice_id}`} className="font-medium text-accent-ink hover:underline">{a.invoice_number ?? a.public_id}</Link>{a.invoice_id === invoiceId && <span className="ml-1.5 text-[12px] text-ink-3">(this invoice)</span>}</Td>
                      <Td><Badge tone={a.status === 'committed' ? 'good' : a.status === 'reserved' ? 'accent' : 'neutral'}>{a.status}</Badge></Td>
                      <Td right className="text-ink-2">{inr(a.amount)}</Td>
                      <Td right className="font-medium">{inr(a.amount_at_po_price)}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
          </Card>
        </div>
      )}
      {po && (
        <p className="text-[12.5px] text-ink-3">PO lines: {po.lines.map((l) => `#${l.line_no} ${l.item_code ?? ''} ${num(l.quantity)} ${l.uom} @ ${inr(l.unit_price)}`).join(' · ')} <ArrowRight className="inline size-3" /> PO taxable total {inr(po.taxable_total)}</p>
      )}
    </div>
  )
}

export function resolvedLabel(resolvedBy: string): string {
  const [kind, ref] = resolvedBy.split(':')
  if (kind === 'memory') return `EXM-${ref.padStart(4, '0')}`
  if (kind === 'review') return `reviewer decision #${ref}`
  return resolvedBy
}
