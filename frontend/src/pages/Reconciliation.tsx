import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, CheckCircle2, GitCompareArrows, Search, XCircle } from 'lucide-react'
import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { StatTile } from '../components/charts'
import { ReconciliationView } from '../components/ReconciliationView'
import { Badge, Card, CodeChip, Empty, ErrorState, Input, Loading, Modal, PageHeader, Select, StatusBadge, Table, Td, Th } from '../components/ui'
import { api } from '../lib/api'
import { inr } from '../lib/format'

interface Row {
  invoice_id: number; public_id: string; invoice_number: string | null; status: string; vendor: string | null; po_number: string | null
  match_status: string; match_type: string | null; po_identification: string | null; po_value: string | null; previously_allocated: string | null
  this_invoice_at_po_price: string | null; remaining_after: string | null; invoice_total: string | null; mapping_confidence: number | null
  lines: number; lines_matched: number; allocation: string | null; open_findings: string[]; resolved_findings: string[]; summary: string | null
  excess_over_po: string; balance_reserved: boolean
}
const TONE: Record<string, 'good' | 'warn' | 'bad' | 'neutral'> = { matched: 'good', discrepancy: 'warn', partial: 'warn', unmatched: 'bad', no_po: 'bad', ambiguous: 'bad' }

export default function Reconciliation() {
  const q = useQuery({ queryKey: ['reconciliations'], queryFn: () => api.get<{ items: Row[] }>('/reconciliations').then((r) => r.items), refetchInterval: 15000 })
  const [filter, setFilter] = useState<'all' | 'clean' | 'issues'>('all')
  const [search, setSearch] = useState('')
  const [open, setOpen] = useState<Row | null>(null)

  const rows = useMemo(() => (q.data ?? []).filter((r) => {
    if (filter === 'clean' && r.open_findings.length) return false
    if (filter === 'issues' && !r.open_findings.length) return false
    const s = search.toLowerCase()
    return !s || [r.invoice_number, r.vendor, r.po_number, r.public_id].some((x) => x?.toLowerCase().includes(s))
  }), [q.data, filter, search])
  const counts = useMemo(() => ({
    total: q.data?.length ?? 0,
    clean: q.data?.filter((r) => !r.open_findings.length).length ?? 0,
    issues: q.data?.filter((r) => r.open_findings.length).length ?? 0,
    resolved: q.data?.filter((r) => r.resolved_findings.length).length ?? 0,
  }), [q.data])

  return (
    <>
      <PageHeader title="PO / GRN matching center" subtitle="Three-way match of every invoice that reached PO matching: invoice ↔ purchase order ↔ goods received, with cumulative PO utilisation. Results are the pipeline's stored evidence." />
      {q.isLoading && <Card><Loading rows={6} /></Card>}
      {q.error && <ErrorState error={q.error} onRetry={() => q.refetch()} />}
      {q.data && (
        <>
          <div className="mb-5 grid grid-cols-2 gap-4 lg:grid-cols-4">
            <StatTile label="Invoices matched against a PO" value={counts.total} icon={<GitCompareArrows className="size-4" />} onClick={() => setFilter('all')} />
            <StatTile tone="good" label="Clean three-way match" value={counts.clean} icon={<CheckCircle2 className="size-4 text-good" />} onClick={() => setFilter('clean')} />
            <StatTile tone="warn" label="Open matching exceptions" value={counts.issues} icon={<AlertTriangle className="size-4 text-warn" />} onClick={() => setFilter('issues')} />
            <StatTile tone="accent" label="Resolved (memory / reviewer)" value={counts.resolved} icon={<CheckCircle2 className="size-4 text-accent" />} />
          </div>
          <Card padded={false}>
            <div className="flex flex-wrap items-center gap-2.5 border-b border-line px-5 py-3">
              <div className="relative min-w-[220px] flex-1 sm:max-w-sm">
                <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-ink-3" />
                <Input className="pl-9" placeholder="Filter by invoice, vendor or PO" value={search} onChange={(e) => setSearch(e.target.value)} />
              </div>
              <Select className="w-auto" value={filter} onChange={(e) => setFilter(e.target.value as typeof filter)}>
                <option value="all">All match results</option><option value="clean">Clean match</option><option value="issues">With open exceptions</option>
              </Select>
              <span className="ml-auto text-[12.5px] text-ink-3 num">{rows.length} shown</span>
            </div>
            {rows.length === 0 ? <Empty icon={<GitCompareArrows className="size-5" />} title={q.data.length ? 'No invoices match this filter' : 'No invoice has reached PO matching yet'} /> : (
              <Table>
                <thead><tr><Th>Invoice</Th><Th>Vendor</Th><Th>PO</Th><Th right>Invoice total</Th><Th right>At PO price</Th><Th right>PO balance</Th><Th>Lines</Th><Th>Match</Th><Th>Exceptions</Th><Th>Decision</Th></tr></thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.invoice_id} className="cursor-pointer hover:bg-surface-2" onClick={() => setOpen(r)}>
                      <Td><p className="whitespace-nowrap font-medium">{r.invoice_number ?? r.public_id}</p><p className="text-[12px] text-ink-3">{r.public_id}</p></Td>
                      <Td className="max-w-[200px]"><span className="line-clamp-2">{r.vendor}</span></Td>
                      <Td className="whitespace-nowrap"><p>{r.po_number ?? '—'}</p><p className="text-[12px] text-ink-3">{r.po_identification}</p></Td>
                      <Td right>{inr(r.invoice_total)}</Td>
                      <Td right>{inr(r.this_invoice_at_po_price)}</Td>
                      <Td right>
                        <p>{inr(r.remaining_after)}</p>
                        {Number(r.excess_over_po) > 0 && <p className="whitespace-nowrap text-[12px] font-semibold text-bad-ink">over by {inr(r.excess_over_po)}</p>}
                        {!r.balance_reserved && Number(r.excess_over_po) === 0 && <p className="whitespace-nowrap text-[11.5px] text-ink-3">not reserved</p>}
                      </Td>
                      <Td className="whitespace-nowrap num">{r.lines_matched}/{r.lines}</Td>
                      <Td><Badge tone={TONE[r.match_status] ?? 'neutral'} icon={r.match_status === 'matched' ? <CheckCircle2 className="size-3" /> : r.match_status === 'unmatched' ? <XCircle className="size-3" /> : <AlertTriangle className="size-3" />}>{r.match_status}</Badge>
                        {r.allocation && <p className="mt-1 text-[11.5px] text-ink-3">balance {r.allocation}</p>}</Td>
                      <Td>
                        <div className="flex max-w-[260px] flex-wrap gap-1">
                          {r.open_findings.map((c) => <CodeChip key={c} code={c} />)}
                          {r.resolved_findings.map((c) => <Badge key={c} tone="good" title="resolved">{c.toLowerCase().replace(/_/g, ' ')} ✓</Badge>)}
                          {!r.open_findings.length && !r.resolved_findings.length && <span className="text-ink-3">—</span>}
                        </div>
                      </Td>
                      <Td><StatusBadge status={r.status} /></Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
          </Card>
        </>
      )}
      {open && (
        <Modal wide open onClose={() => setOpen(null)} title={`${open.invoice_number ?? open.public_id} · ${open.po_number ?? 'no PO'}`} subtitle={open.vendor ?? undefined}
          footer={<Link to={`/invoices/${open.invoice_id}`} className="text-[13px] font-medium text-accent-ink hover:underline">Open full invoice →</Link>}>
          <ReconciliationView invoiceId={open.invoice_id} />
        </Modal>
      )}
    </>
  )
}
