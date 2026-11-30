import { useQuery } from '@tanstack/react-query'
import { Mail } from 'lucide-react'
import { useState } from 'react'
import { DraftCard } from '../components/Drafts'
import { Card, Empty, ErrorState, Loading, PageHeader, Tabs } from '../components/ui'
import { api } from '../lib/api'
import type { Communication } from '../lib/types'

type View = 'draft' | 'stale' | 'approved' | 'discarded' | 'all'

export default function Communications() {
  const [view, setView] = useState<View>('draft')
  const q = useQuery({ queryKey: ['comms', 'all'], queryFn: () => api.get<{ items: Communication[] }>('/communications').then((r) => r.items), refetchInterval: 15000 })
  const all = q.data ?? []
  const pick = (v: View) => all.filter((c) => v === 'all' ? true : v === 'stale' ? c.status === 'draft' && c.outdated : c.status === v)
  const shown = pick(view)
  return (
    <>
      <PageHeader title="Vendor emails" subtitle="Drafts are written only from verified invoice facts. A person edits and approves every one; nothing is sent automatically. Drafts a reviewer edited are never regenerated — they are flagged when they go stale." />
      <Card padded={false} className="mb-5">
        <div className="px-5 pt-2">
          <Tabs<View> value={view} onChange={setView} tabs={[
            { key: 'draft', label: 'Drafts', count: pick('draft').length },
            { key: 'stale', label: 'Stale drafts', count: pick('stale').length },
            { key: 'approved', label: 'Approved (ready to send)', count: pick('approved').length },
            { key: 'discarded', label: 'Discarded', count: pick('discarded').length },
            { key: 'all', label: 'All', count: all.length },
          ]} />
        </div>
      </Card>
      {q.isLoading && <Card><Loading rows={5} /></Card>}
      {q.error && <ErrorState error={q.error} onRetry={() => q.refetch()} />}
      {q.data && shown.length === 0 && <Card><Empty icon={<Mail className="size-5" />} title="Nothing here" body={view === 'stale' ? 'No edited draft has gone out of date.' : undefined} /></Card>}
      <div className="grid gap-4 xl:grid-cols-2">{shown.map((c) => <DraftCard key={c.id} draft={c} showInvoice />)}</div>
    </>
  )
}
