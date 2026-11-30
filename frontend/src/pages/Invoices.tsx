import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight, FileText, Search, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { Badge, Button, Card, CodeChip, Empty, ErrorState, Input, Loading, PageHeader, Select, StatusBadge, Table, Td, Th, cx, useRules } from '../components/ui'
import { api } from '../lib/api'
import { date, inr } from '../lib/format'
import type { InvoiceListItem, Page, Vendor } from '../lib/types'

const PAGE = 25
const STATUSES = ['', 'PENDING', 'APPROVED', 'REJECTED', 'PROCESSING']

export default function Invoices() {
  const nav = useNavigate()
  const [params, setParams] = useSearchParams()
  const status = params.get('status') ?? ''
  const exception = params.get('exception') ?? ''
  const vendorId = params.get('vendor_id') ?? ''
  const q = params.get('q') ?? ''
  const offset = Number(params.get('offset') ?? 0)
  const [search, setSearch] = useState(q)
  useEffect(() => setSearch(q), [q])

  const set = (k: string, v: string) => {
    const p = new URLSearchParams(params)
    if (v) p.set(k, v); else p.delete(k)
    if (k !== 'offset') p.delete('offset')
    setParams(p, { replace: true })
  }
  useEffect(() => {
    const t = setTimeout(() => { if (search !== q) set('q', search.trim()) }, 350)
    return () => clearTimeout(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [search])

  const qs = new URLSearchParams({ limit: String(PAGE), offset: String(offset) })
  if (status) qs.set('status', status)
  if (exception) qs.set('exception', exception)
  if (vendorId) qs.set('vendor_id', vendorId)
  if (q) qs.set('q', q)
  const list = useQuery({ queryKey: ['invoices', qs.toString()], queryFn: () => api.get<Page<InvoiceListItem>>(`/invoices?${qs}`), placeholderData: keepPreviousData, refetchInterval: 10000 })
  const vendors = useQuery({ queryKey: ['vendors'], queryFn: () => api.get<Vendor[]>('/vendors'), staleTime: 60000 })
  const rules = useRules()
  const vName = (id: number | null) => vendors.data?.find((v) => v.id === id)?.legal_name

  const filtered = !!(status || exception || vendorId || q)
  return (
    <>
      <PageHeader title="Invoice queue" subtitle="Every invoice record with its current decision. Filters and search run on the server." />
      <Card padded={false}>
        <div className="flex flex-wrap items-center gap-2.5 border-b border-line px-5 py-3">
          <div className="relative min-w-[220px] flex-1 sm:max-w-sm">
            <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-ink-3" />
            <Input className="pl-9" placeholder="Search invoice no., vendor, PO, APN id" value={search} onChange={(e) => setSearch(e.target.value)} aria-label="Search invoices" />
          </div>
          <Select className="w-auto" value={status} onChange={(e) => set('status', e.target.value)} aria-label="Status">
            {STATUSES.map((s) => <option key={s} value={s}>{s ? s.charAt(0) + s.slice(1).toLowerCase() : 'All statuses'}</option>)}
          </Select>
          <Select className="w-auto max-w-[240px]" value={vendorId} onChange={(e) => set('vendor_id', e.target.value)} aria-label="Vendor">
            <option value="">All vendors</option>
            {vendors.data?.map((v) => <option key={v.id} value={v.id}>{v.vendor_code} · {v.legal_name}</option>)}
          </Select>
          <Select className="w-auto max-w-[260px]" value={exception} onChange={(e) => set('exception', e.target.value)} aria-label="Finding">
            <option value="">Any finding</option>
            {rules.data && Object.entries(rules.data).sort((a, b) => a[1].label.localeCompare(b[1].label)).map(([code, r]) => <option key={code} value={code}>{r.label}</option>)}
          </Select>
          {filtered && <Button size="sm" variant="ghost" icon={<X className="size-3.5" />} onClick={() => setParams({}, { replace: true })}>Clear</Button>}
          <span className="ml-auto text-[12.5px] text-ink-3 num">{list.data ? `${list.data.total} invoice(s)` : ''}</span>
        </div>
        {list.isLoading && <div className="p-5"><Loading rows={8} /></div>}
        {list.error && <div className="p-5"><ErrorState error={list.error} onRetry={() => list.refetch()} /></div>}
        {list.data && list.data.items.length === 0 && (
          <Empty icon={<FileText className="size-5" />} title={filtered ? 'No invoices match these filters' : 'No invoices yet'}
            body={filtered ? 'Try clearing a filter.' : 'Processed invoices appear here.'} />
        )}
        {list.data && list.data.items.length > 0 && (
          <div className={cx(list.isPlaceholderData && 'opacity-60')}>
            <Table>
              <thead>
                <tr><Th>Invoice</Th><Th>Vendor</Th><Th>PO</Th><Th>Date</Th><Th right>Amount</Th><Th>Status</Th><Th>Open findings</Th><Th>Assigned</Th></tr>
              </thead>
              <tbody>
                {list.data.items.map((i) => (
                  <tr key={i.id} className="cursor-pointer hover:bg-surface-2" onClick={() => nav(`/invoices/${i.id}`)}>
                    <Td>
                      <p className="whitespace-nowrap font-medium text-ink">{i.invoice_number ?? <span className="italic text-ink-3">no number</span>}</p>
                      <p className="text-[12px] text-ink-3">{i.public_id}{i.is_demo && <Badge className="ml-1.5 !py-0 !text-[11px]">demo history</Badge>}</p>
                    </Td>
                    <Td className="max-w-[220px]"><span className="line-clamp-2">{vName(i.vendor_id) ?? i.vendor_name_extracted ?? <span className="italic text-ink-3">not identified</span>}</span></Td>
                    <Td className="whitespace-nowrap text-ink-2">{i.po_number ?? '—'}</Td>
                    <Td className="whitespace-nowrap text-ink-2">{date(i.invoice_date)}</Td>
                    <Td right className="whitespace-nowrap font-medium">{inr(i.grand_total)}</Td>
                    <Td><StatusBadge status={i.status} /></Td>
                    <Td>
                      <div className="flex max-w-[340px] flex-wrap gap-1">
                        {i.decision_codes.slice(0, 3).map((c) => <CodeChip key={c} code={c} />)}
                        {i.decision_codes.length > 3 && <Badge>+{i.decision_codes.length - 3}</Badge>}
                        {!i.decision_codes.length && <span className="text-ink-3">—</span>}
                      </div>
                    </Td>
                    <Td className="whitespace-nowrap text-ink-2">{i.assigned_reviewer ?? '—'}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
            <div className="flex items-center justify-between px-5 py-3 text-[12.5px] text-ink-3">
              <span className="num">{offset + 1}–{Math.min(offset + PAGE, list.data.total)} of {list.data.total}</span>
              <div className="flex gap-2">
                <Button size="sm" disabled={offset === 0} icon={<ChevronLeft className="size-3.5" />} onClick={() => set('offset', String(Math.max(0, offset - PAGE)))}>Previous</Button>
                <Button size="sm" disabled={offset + PAGE >= list.data.total} onClick={() => set('offset', String(offset + PAGE))}>Next<ChevronRight className="size-3.5" /></Button>
              </div>
            </div>
          </div>
        )}
      </Card>
    </>
  )
}
