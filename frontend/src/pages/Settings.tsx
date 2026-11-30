import { useQuery } from '@tanstack/react-query'
import { Cpu, Database, History, PencilLine, RotateCcw, ShieldAlert, Users } from 'lucide-react'
import { useState } from 'react'
import { Badge, Button, Card, ErrorState, Field, Input, Loading, Modal, PageHeader, Table, Tabs, Td, Textarea, Th } from '../components/ui'
import { WorkflowGraphCard } from '../components/WorkflowGraph'
import { useAction } from '../lib/actions'
import { api } from '../lib/api'
import { dateTime, humanize, inr } from '../lib/format'
import { useSession } from '../lib/session'
import type { ConfigEntry, LlmStatus, Vendor } from '../lib/types'

type View = 'config' | 'vendors' | 'system'

export default function Settings() {
  const [view, setView] = useState<View>('config')
  return (
    <>
      <PageHeader title="Settings" subtitle="Business rules are versioned configuration: every change records who, when and why. Master data is read-only here." />
      <div className="mb-5"><Tabs<View> value={view} onChange={setView} tabs={[{ key: 'config', label: 'Business rules' }, { key: 'vendors', label: 'Vendor master' }, { key: 'system', label: 'System & demo' }]} /></div>
      {view === 'config' && <ConfigTab />}
      {view === 'vendors' && <VendorsTab />}
      {view === 'system' && <SystemTab />}
    </>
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
    <Card padded={false} title={<span className="flex items-center gap-2"><Users className="size-4" />Vendor master (synthetic)</span>}>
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
