import { useQuery } from '@tanstack/react-query'
import { ArrowRight, CornerDownRight, GitBranch } from 'lucide-react'
import { api } from '../lib/api'
import { humanize } from '../lib/format'
import { Badge, Card, ErrorState, Loading } from './ui'

interface GraphData { nodes: string[]; edges: { source: string; target: string; conditional: boolean }[]; mermaid: string }
interface Workflow { engine: string; version: string; document: GraphData; invoice: GraphData }

const BRANCHES = new Set(['unreadable', 'not_invoice', 'finalise_stopped'])
const LABEL: Record<string, string> = {
  text_extraction: 'Text extraction', structuring: 'Field extraction', po_match: 'PO match', grn_match: 'GRN match',
  exceptions: 'Exception memory', finalise_stopped: 'Finalise early stop', not_invoice: 'Not an invoice', invoices: 'Invoice graph ×N',
}
const label = (n: string) => LABEL[n] ?? humanize(n)

function Flow({ g }: { g: GraphData }) {
  const main = g.nodes.filter((n) => !BRANCHES.has(n))
  const branches = g.nodes.filter((n) => BRANCHES.has(n))
  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center gap-1.5">
        {main.map((n, i) => (
          <span key={n} className="inline-flex items-center gap-1.5">
            <span className="rounded-md border border-line bg-surface-2 px-2 py-1 text-[12.5px] font-medium text-ink">{label(n)}</span>
            {i < main.length - 1 && <ArrowRight className="size-3.5 text-ink-3" />}
          </span>
        ))}
        <ArrowRight className="size-3.5 text-ink-3" /><span className="text-[12px] text-ink-3">end</span>
      </div>
      {branches.map((b) => {
        const from = g.edges.filter((e) => e.target === b).map((e) => e.source).sort((a, c) => main.indexOf(a) - main.indexOf(c))
        return (
          <p key={b} className="flex flex-wrap items-center gap-1.5 text-[12.5px] text-ink-2">
            <CornerDownRight className="size-3.5 text-ink-3" />
            conditional edge from {from.length === main.length || from.length > 4 ? 'every stage' : from.map(label).join(', ')} →
            <Badge tone="warn">{label(b)}</Badge> → end
          </p>
        )
      })}
    </div>
  )
}

export function WorkflowGraphCard() {
  const q = useQuery({ queryKey: ['workflow-graph'], queryFn: () => api.get<Workflow>('/workflow/graph'), staleTime: Infinity })
  return (
    <Card title={<span className="flex items-center gap-2"><GitBranch className="size-4" />Workflow engine</span>}
      subtitle="The pipeline runs as compiled LangGraph state graphs — drawn here from the running graphs, not a static picture">
      {q.isLoading && <Loading />}
      {q.error && <ErrorState error={q.error} />}
      {q.data && (
        <div className="space-y-5">
          <p className="text-[13px] text-ink-2"><Badge tone="accent">{q.data.engine} {q.data.version}</Badge> <span className="ml-1">Stages are graph nodes; early stops are conditional edges. The LLM only interprets text inside field extraction — every decision is deterministic code.</span></p>
          <div><p className="mb-2 text-[12px] font-semibold uppercase tracking-wide text-ink-3">Document graph</p><Flow g={q.data.document} /></div>
          <div><p className="mb-2 text-[12px] font-semibold uppercase tracking-wide text-ink-3">Invoice graph (once per invoice in the file)</p><Flow g={q.data.invoice} /></div>
        </div>
      )}
    </Card>
  )
}
