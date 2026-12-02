import { useQuery } from '@tanstack/react-query'
import { Cpu, Database, Download, History, PencilLine, RotateCcw, ShieldAlert, UploadCloud, Users } from 'lucide-react'
import { useRef, useState } from 'react'
import { Badge, Button, Card, ErrorState, Field, Input, Loading, Modal, PageHeader, Table, Tabs, Td, Textarea, Th } from '../components/ui'
import { WorkflowGraphCard } from '../components/WorkflowGraph'
import { useAction } from '../lib/actions'
import { api } from '../lib/api'
import { dateTime, humanize, inr } from '../lib/format'
import { useSession } from '../lib/session'
import type { ConfigEntry, LlmStatus, Vendor } from '../lib/types'

type View = 'config' | 'vendors' | 'erp' | 'import' | 'system'

export default function Settings() {
  const [view, setView] = useState<View>('config')
  return (
    <>
      <PageHeader title="Settings" subtitle="Manage business rules and company master data. Changes to master data are restricted to administrators and recorded in the audit trail." />
      <div className="mb-5"><Tabs<View> value={view} onChange={setView} tabs={[{ key: 'config', label: 'Business rules' }, { key: 'vendors', label: 'Vendor master' }, { key: 'erp', label: 'ERP integration' }, { key: 'import', label: 'Master-data import' }, { key: 'system', label: 'System & demo' }]} /></div>
      {view === 'config' && <ConfigTab />}
      {view === 'vendors' && <VendorsTab />}
      {view === 'erp' && <ErpTab onOpenCsv={() => setView('import')} />}
      {view === 'import' && <MasterDataImport />}
      {view === 'system' && <SystemTab />}
    </>
  )
}

function ErpTab({ onOpenCsv }: { onOpenCsv: () => void }) {
  return (
    <div className="space-y-5">
      <Card title="ERP connection" subtitle="SAP connector design; live ERP synchronization is not implemented or configured.">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone="neutral">Not connected</Badge>
          <span className="text-[13px] text-ink-2">No SAP product, API, authentication method, or network route has been confirmed.</span>
        </div>
        <p className="mt-4 text-[13px] text-ink-2">
          The planned integration is modular: a product-specific adapter will read vendor, PO/line, and goods-receipt data, map it to validated AP Nexus master records, and pass it through a shared audited sync process. SAP ECC, S/4HANA, and Business One require separate verification against the customer&apos;s version and configuration.
        </p>
        <p className="mt-3 text-[13px] text-ink-2">
          No credentials are requested or stored here. Before a connector can be built, the SAP administrator must confirm the product/version, official API specifications, approved read-only authentication, and backend network access.
        </p>
        <p className="mt-3 text-[12.5px] text-ink-3">
          The detailed mapping and prerequisites are documented in <code className="font-mono">docs/erp_integration.md</code>. CSV upload remains the active master-data path.
        </p>
        <div className="mt-4 flex flex-wrap gap-2">
          <Button variant="primary" onClick={onOpenCsv}>Use CSV import</Button>
          <a className="inline-flex h-9 items-center rounded-lg border border-line-strong px-3.5 text-[13.5px] font-medium text-ink hover:bg-surface-2"
            href="https://api.sap.com/" target="_blank" rel="noreferrer">SAP Business Accelerator Hub</a>
        </div>
      </Card>
      <Card title="Planned sync scope">
        <ul className="list-disc space-y-1 pl-5 text-[13px] text-ink-2">
          <li>Vendors and supplier identity fields.</li>
          <li>Purchase-order headers and line items.</li>
          <li>Goods receipts with accepted and received quantities tied to PO lines.</li>
        </ul>
        <p className="mt-3 text-[12.5px] text-warn-ink">A future sync will supply matching data only. It will not auto-approve invoices or create payment instructions.</p>
      </Card>
    </div>
  )
}

type ImportFiles = { vendors_file: File | null; purchase_orders_file: File | null; goods_receipts_file: File | null }
type ImportResult = { vendors: number; purchase_orders: number; po_lines: number; goods_receipts: number; receipt_lines: number }
const CSV_TEMPLATES: { key: keyof ImportFiles; label: string; headers: string }[] = [
  { key: 'vendors_file', label: 'Vendors', headers: 'vendor_code,legal_name,state_code,gstin,trade_name,aliases,email,phone,address,status,status_reason,approved_currency,risk_level,payment_terms_days' },
  { key: 'purchase_orders_file', label: 'Purchase orders and lines', headers: 'po_number,vendor_code,po_date,status,currency,taxable_total,payment_terms,place_of_supply,price_tolerance_pct,qty_tolerance_pct,notes,line_no,item_code,description,hsn_sac,quantity,uom,unit_price,gst_rate' },
  { key: 'goods_receipts_file', label: 'Goods receipts', headers: 'po_number,grn_number,receipt_date,status,received_by,notes,line_no,received_qty,accepted_qty' },
]

function downloadCsvTemplate(label: string, headers: string) {
  const blob = new Blob([`${headers}\r\n`], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${label.toLowerCase().replace(/[^a-z0-9]+/g, '-')}-template.csv`
  anchor.click()
  URL.revokeObjectURL(url)
}

function MasterDataImport() {
  const { can } = useSession()
  const [files, setFiles] = useState<ImportFiles>({ vendors_file: null, purchase_orders_file: null, goods_receipts_file: null })
  const inputs = useRef<Record<keyof ImportFiles, HTMLInputElement | null>>({ vendors_file: null, purchase_orders_file: null, goods_receipts_file: null })
  const importAction = useAction((form: FormData) => api.uploadStrict<ImportResult & { status: string }>('/master-data/import', form), {
    success: (r) => `Master data imported: ${r.vendors} vendors, ${r.purchase_orders} POs and ${r.goods_receipts} receipts`,
    successBody: (r) => `${r.po_lines} PO lines and ${r.receipt_lines} receipt lines created. Re-process affected invoices to run matching against the new data.`,
    onSuccess: () => {
      setFiles({ vendors_file: null, purchase_orders_file: null, goods_receipts_file: null })
      Object.values(inputs.current).forEach((input) => { if (input) input.value = '' })
    },
  })

  function submit() {
    const form = new FormData()
    CSV_TEMPLATES.forEach(({ key }) => { if (files[key]) form.append(key, files[key]!) })
    importAction.mutate(form)
  }

  return (
    <div className="space-y-5">
      <Card title="Import company master data" subtitle="CSV imports are all-or-nothing. Each successful import is recorded in the audit trail.">
        {!can('admin') ? (
          <p className="text-[13px] text-ink-2"><ShieldAlert className="mr-1.5 inline size-4" />Only administrators can import master data.</p>
        ) : (
          <>
            <p className="mb-4 text-[13px] text-ink-2">
              Select one or more files. PO rows repeat the PO header once per line item; receipt rows repeat the GRN header once per received PO line. You can import vendors, POs and receipts together or reference master data already loaded.
            </p>
            <div className="grid gap-4 lg:grid-cols-3">
              {CSV_TEMPLATES.map(({ key, label, headers }) => (
                <Field key={key} label={label} hint={<button type="button" className="inline-flex items-center gap-1 text-accent-ink hover:underline" onClick={() => downloadCsvTemplate(label, headers)}><Download className="size-3.5" />Download CSV header</button>}>
                  <input
                    ref={(el) => { inputs.current[key] = el }}
                    className="block w-full text-[12.5px] text-ink-2 file:mr-2 file:rounded-md file:border file:border-line-strong file:bg-surface file:px-2 file:py-1.5 file:text-[12px] file:font-medium file:text-ink"
                    type="file" accept=".csv,text/csv"
                    onChange={(e) => setFiles((current) => ({ ...current, [key]: e.target.files?.[0] ?? null }))}
                  />
                </Field>
              ))}
            </div>
            <div className="mt-4 flex flex-wrap items-center gap-3">
              <Button variant="primary" icon={<UploadCloud className="size-4" />} loading={importAction.isPending}
                disabled={!Object.values(files).some(Boolean)} onClick={submit}>Import selected CSVs</Button>
              <span className="text-[12px] text-ink-3">UTF-8 CSV · max 5 MB per file · max 10,000 rows per file</span>
            </div>
          </>
        )}
      </Card>
      <Card title="Required CSV columns" subtitle="Columns can be in any order. Download the header templates above.">
        <ul className="space-y-2 text-[12.5px] text-ink-2">
          <li><strong className="text-ink">Vendors:</strong> vendor_code, legal_name, state_code. GSTIN is optional, but when supplied it must pass structural checks and match state_code. Separate aliases with |.</li>
          <li><strong className="text-ink">POs:</strong> po_number, vendor_code, po_date (YYYY-MM-DD), taxable_total, place_of_supply, line_no, description, quantity, uom, unit_price, gst_rate. Include one row per line and repeat PO header fields.</li>
          <li><strong className="text-ink">Receipts:</strong> po_number, grn_number, receipt_date (YYYY-MM-DD), line_no, received_qty, accepted_qty. Quantities must reflect actual goods received; accepted_qty cannot exceed received_qty.</li>
        </ul>
        <p className="mt-3 text-[12.5px] text-warn-ink">Importing a PO does not create a goods receipt. Without an actual matching receipt, invoices remain in review; this tool never fabricates receipt or payment data.</p>
      </Card>
    </div>
  )
}

function ConfigTab() {
  const { can } = useSession()
  const q = useQuery({ queryKey: ['config'], queryFn: () => api.get<ConfigEntry[]>('/config') })
  const [edit, setEdit] = useState<ConfigEntry | null>(null)
  if (q.isLoading) return <Card><Loading rows={8} /></Card>
  if (q.error) return <ErrorState error={q.error} />
  const groups = [...new Set(q.data!.map((c) => c.category))]
  return (
    <div className="space-y-5">
      {!can('admin') && <p className="rounded-lg border border-line bg-surface-2 px-4 py-2.5 text-[13px] text-ink-2"><ShieldAlert className="mr-1.5 inline size-4" />Only administrators can change business rules. You can view them and their history.</p>}
      {groups.map((g) => (
        <Card key={g} title={humanize(g)} padded={false}>
          <Table>
            <thead><tr><Th>Setting</Th><Th>Value</Th><Th>Version</Th><Th>Last change</Th><Th /></tr></thead>
            <tbody>
              {q.data!.filter((c) => c.category === g).map((c) => (
                <tr key={c.key}>
                  <Td className="max-w-[380px]"><p className="font-mono text-[12.5px] font-medium text-ink">{c.key}</p><p className="mt-0.5 text-[12.5px] text-ink-3">{c.description}</p></Td>
                  <Td className="max-w-[260px]"><code className="break-words rounded bg-surface-3 px-1.5 py-0.5 font-mono text-[12.5px]">{JSON.stringify(c.value)}</code></Td>
                  <Td className="num">v{c.version}</Td>
                  <Td className="text-[12.5px] text-ink-2"><p>{c.changed_by} · {dateTime(c.created_at)}</p>{c.change_reason && <p className="text-ink-3">“{c.change_reason}”</p>}</Td>
                  <Td>{can('admin') && <Button size="sm" variant="ghost" icon={<PencilLine className="size-3.5" />} onClick={() => setEdit(c)}>Change</Button>}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        </Card>
      ))}
      {edit && <ConfigEdit entry={edit} onClose={() => setEdit(null)} />}
    </div>
  )
}

function ConfigEdit({ entry, onClose }: { entry: ConfigEntry; onClose: () => void }) {
  const [value, setValue] = useState(JSON.stringify(entry.value))
  const [reason, setReason] = useState('')
  let parsed: unknown = undefined
  let parseError: string | null = null
  try { parsed = JSON.parse(value) } catch { parseError = 'Enter a JSON value, e.g. "500000", 2.5, true or ["A","B"]' }
  const save = useAction(() => api.put(`/config/${entry.key}`, { value: parsed, reason }), { success: `${entry.key} updated (new version)`, onSuccess: onClose })
  const history = useQuery({ queryKey: ['config-history', entry.key], queryFn: () => api.get<ConfigEntry[]>(`/config/${entry.key}/history`) })
  return (
    <Modal open onClose={onClose} title={entry.key} subtitle={entry.description}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={save.isPending} disabled={!!parseError || reason.trim().length < 3} onClick={() => save.mutate(undefined)}>Save new version</Button></>}>
      <div className="space-y-3">
        <Field label={`Value (${entry.value_type})`} error={parseError}><Input className="font-mono" value={value} onChange={(e) => setValue(e.target.value)} /></Field>
        <Field label="Reason for the change"><Textarea rows={2} value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
        <p className="text-[12px] text-ink-3">The server validates the value and refuses unsafe changes (e.g. making duplicates memory-eligible).</p>
        {history.data && (
          <div>
            <p className="mb-1.5 flex items-center gap-1.5 text-[12px] font-semibold uppercase tracking-wide text-ink-3"><History className="size-3.5" />History</p>
            <ul className="space-y-1 text-[12.5px] text-ink-2">{history.data.map((h) => <li key={h.version}>v{h.version} · <code className="font-mono">{JSON.stringify(h.value)}</code> · {h.changed_by} · {dateTime(h.created_at)}{h.change_reason ? ` — ${h.change_reason}` : ''}</li>)}</ul>
          </div>
        )}
      </div>
    </Modal>
  )
}

function VendorsTab() {
  const q = useQuery({ queryKey: ['vendors'], queryFn: () => api.get<Vendor[]>('/vendors') })
  if (q.isLoading) return <Card><Loading rows={6} /></Card>
  if (q.error) return <ErrorState error={q.error} />
  return (
    <Card padded={false} title={<span className="flex items-center gap-2"><Users className="size-4" />Vendor master</span>}>
      <Table>
        <thead><tr><Th>Code</Th><Th>Vendor</Th><Th>GSTIN</Th><Th>State</Th><Th>Status</Th><Th>Risk</Th><Th>Terms</Th><Th>Bank</Th></tr></thead>
        <tbody>{q.data!.map((v) => (
          <tr key={v.id}>
            <Td className="font-mono">{v.vendor_code}</Td>
            <Td><p className="font-medium">{v.legal_name}</p>{v.email && <p className="text-[12px] text-ink-3">{v.email}</p>}</Td>
            <Td className="font-mono text-[12.5px]">{v.gstin ?? '—'}</Td>
            <Td>{v.state_code}</Td>
            <Td><Badge tone={v.status === 'active' ? 'good' : v.status === 'blocked' ? 'bad' : 'neutral'}>{v.status}</Badge>{v.status_reason && <p className="mt-0.5 max-w-[220px] text-[11.5px] text-ink-3">{v.status_reason}</p>}</Td>
            <Td>{v.risk_level}</Td>
            <Td>{v.payment_terms_days ? `${v.payment_terms_days} days` : '—'}</Td>
            <Td className="font-mono text-[12px] text-ink-3">{v.bank_account_masked ?? '—'}</Td>
          </tr>
        ))}</tbody>
      </Table>
    </Card>
  )
}

function SystemTab() {
  const { can, user } = useSession()
  const llm = useQuery({ queryKey: ['llm'], queryFn: () => api.get<LlmStatus>('/llm/status') })
  const health = useQuery({ queryKey: ['health'], queryFn: () => api.get<{ status: string; environment: string; llm_provider: string; database: string }>('/health') })
  const [confirm, setConfirm] = useState(false)
  const reset = useAction(() => api.post('/demo/reset'), { success: 'Demo data reset — master data re-seeded', onSuccess: () => setConfirm(false) })
  return (
    <div className="grid gap-5 lg:grid-cols-2">
      <div className="lg:col-span-2"><WorkflowGraphCard /></div>
      <Card title={<span className="flex items-center gap-2"><Cpu className="size-4" />Extraction engine</span>} subtitle="The LLM interprets documents; deterministic code makes every decision">
        {llm.data ? (
          <div className="space-y-3 text-[13px]">
            <p>Primary: <span className="font-medium">{llm.data.primary}</span> · fallbacks: <span className="font-medium">{llm.data.fallbacks}</span> · then the offline rule parser · cache {llm.data.cache_enabled ? 'on' : 'off'}</p>
            {llm.data.providers.length === 0 && <p className="text-ink-3">No LLM provider configured — the offline rule parser is used.</p>}
            {llm.data.providers.map((p) => (
              <div key={p.provider} className="rounded-lg border border-line px-3 py-2">
                <p className="font-medium">{p.provider}</p>
                <p className="text-[12.5px] text-ink-3 num">{p.calls} calls · {p.failures} failures · {p.tokens_today.toLocaleString('en-IN')} tokens today{p.cooling_down_s ? ` · cooling down ${p.cooling_down_s}s` : ''}</p>
                {p.last_error && <p className="text-[12px] text-bad-ink">{p.last_error}</p>}
              </div>
            ))}
          </div>
        ) : <Loading />}
      </Card>
      <Card title={<span className="flex items-center gap-2"><Database className="size-4" />System</span>}>
        {health.data && <p className="text-[13px] text-ink-2">Status <Badge tone="good">{health.data.status}</Badge> · environment {health.data.environment} · database {health.data.database}</p>}
        <p className="mt-2 text-[13px] text-ink-2">Signed in as {user?.full_name} ({user?.role}){user?.approval_limit ? ` · approval limit ${inr(user.approval_limit)}` : ''}</p>
        {can('admin') && (
          <div className="mt-5 rounded-lg border border-bad/25 bg-bad-soft/50 p-4">
            <p className="text-[13.5px] font-medium text-ink">Reset demo data</p>
            <p className="mt-1 text-[12.5px] text-ink-2">Deletes all uploads, invoices, decisions and audit history, and re-seeds the synthetic master data. Development only (refused in production).</p>
            <Button className="mt-3" variant="danger" size="sm" icon={<RotateCcw className="size-3.5" />} onClick={() => setConfirm(true)}>Reset…</Button>
          </div>
        )}
      </Card>
      <Modal open={confirm} onClose={() => setConfirm(false)} title="Reset all demo data?" subtitle="This cannot be undone."
        footer={<><Button onClick={() => setConfirm(false)}>Cancel</Button><Button variant="danger" loading={reset.isPending} onClick={() => reset.mutate(undefined)}>Reset demo data</Button></>}>
        <p className="text-[13.5px] text-ink-2">All processed invoices, review history, vendor drafts and audit events will be deleted.</p>
      </Modal>
    </div>
  )
}
