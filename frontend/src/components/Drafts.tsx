import { AlertTriangle, Ban, CheckCircle2, Mail, PencilLine, Send, Trash2, UserPen } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useAction } from '../lib/actions'
import { api } from '../lib/api'
import { dateTime } from '../lib/format'
import { useSession } from '../lib/session'
import type { Communication } from '../lib/types'
import { Badge, Button, Card, CodeChip, Field, Input, Modal, Textarea } from './ui'

/** A vendor email draft. Never sent automatically: a human edits, approves (recipient required) or discards it. */
export function DraftCard({ draft, showInvoice }: { draft: Communication; showInvoice?: boolean }) {
  const { can } = useSession()
  const [editing, setEditing] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const approve = useAction(() => api.post(`/communications/${draft.id}/approve`), { success: 'Draft approved — ready to send (not sent automatically)' })
  const discard = useAction(() => api.post(`/communications/${draft.id}/discard`), { success: 'Draft discarded' })
  const isDraft = draft.status === 'draft'
  const stale = isDraft && draft.outdated

  return (
    <Card padded={false} className={stale ? 'border-warn/60' : undefined}>
      <div className="flex flex-wrap items-start justify-between gap-2 border-b border-line px-5 py-3">
        <div className="min-w-0">
          <p className="flex items-center gap-2 text-[13.5px] font-semibold text-ink"><Mail className="size-4 shrink-0 text-ink-3" /><span className="truncate">{draft.subject}</span></p>
          <p className="mt-0.5 text-[12px] text-ink-3">
            {draft.kind === 'rejection' ? 'Rejection notice' : 'Information request'} · to {draft.recipient ?? <span className="text-bad-ink">no recipient (vendor unknown)</span>}
            {draft.recipient_set_by && ` (set by ${draft.recipient_set_by})`} · created {dateTime(draft.created_at)}
            {showInvoice && <> · <Link to={`/invoices/${draft.invoice_id}`} className="text-accent-ink hover:underline">invoice #{draft.invoice_id}</Link></>}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {draft.status === 'draft' && <Badge tone="accent">draft</Badge>}
          {draft.status === 'approved' && <Badge tone="good" icon={<CheckCircle2 className="size-3" />}>approved by {draft.approved_by}</Badge>}
          {draft.status === 'discarded' && <Badge icon={<Ban className="size-3" />}>discarded</Badge>}
          {draft.edited_by && <Badge tone="accent" icon={<UserPen className="size-3" />} title="A person edited the wording; re-decisions never overwrite it">edited by {draft.edited_by}</Badge>}
        </div>
      </div>

      {stale && (
        <div className="flex gap-2.5 border-b border-warn/40 bg-warn-soft px-5 py-2.5 text-[12.5px] text-warn-ink" role="status">
          <AlertTriangle className="mt-0.5 size-4 shrink-0" />
          <div>
            <p className="font-semibold">Stale draft — the invoice's findings changed after this draft was edited</p>
            <p className="mt-0.5">{draft.outdated_reason}. Your wording was kept. Edit and save it to confirm it matches what is open now; it cannot be approved until then.</p>
            {draft.current_codes && (
              <p className="mt-1 flex flex-wrap items-center gap-1">Written for: {draft.codes.map((c) => <CodeChip key={c} code={c} />)} · open now: {draft.current_codes.length ? draft.current_codes.map((c) => <CodeChip key={c} code={c} />) : 'none'}</p>
            )}
          </div>
        </div>
      )}
      {draft.status === 'discarded' && draft.discarded_reason && <p className="border-b border-line bg-surface-2 px-5 py-2 text-[12.5px] text-ink-3">Discarded: {draft.discarded_reason}</p>}

      <div className="px-5 py-3">
        <pre className={`whitespace-pre-wrap break-words font-sans text-[13px] leading-relaxed text-ink-2 ${expanded ? '' : 'line-clamp-6'}`}>{draft.body}</pre>
        <button className="mt-1 text-[12.5px] font-medium text-accent-ink hover:underline" onClick={() => setExpanded(!expanded)}>{expanded ? 'Show less' : 'Show full email'}</button>
        {draft.notes.length > 0 && <p className="mt-2 text-[12px] text-ink-3">Reviewer messages included: {draft.notes.length}</p>}
      </div>

      {isDraft && (
        <div className="flex flex-wrap items-center gap-2 border-t border-line px-5 py-3">
          {can('edit_draft') && <Button size="sm" icon={<PencilLine className="size-3.5" />} onClick={() => setEditing(true)}>Edit</Button>}
          {can('approve_draft') && <Button size="sm" variant="primary" icon={<Send className="size-3.5" />} loading={approve.isPending} disabled={!draft.recipient || stale}
            title={stale ? 'Stale — edit and save the draft first' : draft.recipient ? 'Mark ready to send — nothing is sent automatically' : 'Set a recipient first'} onClick={() => approve.mutate(undefined)}>Approve to send</Button>}
          {can('edit_draft') && <Button size="sm" variant="ghost" icon={<Trash2 className="size-3.5" />} loading={discard.isPending} onClick={() => discard.mutate(undefined)}>Discard</Button>}
          <span className="ml-auto text-[11.5px] text-ink-3">No email integration — approval means "ready to send"</span>
        </div>
      )}
      {editing && <EditDraft draft={draft} onClose={() => setEditing(false)} />}
    </Card>
  )
}

function EditDraft({ draft, onClose }: { draft: Communication; onClose: () => void }) {
  const [subject, setSubject] = useState(draft.subject)
  const [body, setBody] = useState(draft.body)
  const [recipient, setRecipient] = useState(draft.recipient ?? '')
  const payload: Record<string, string> = {}
  if (subject !== draft.subject) payload.subject = subject
  if (body !== draft.body) payload.body = body
  if (recipient !== (draft.recipient ?? '')) payload.recipient = recipient
  const save = useAction(() => api.patch(`/communications/${draft.id}`, payload), { success: 'Draft saved — your wording will be kept', onSuccess: onClose })
  return (
    <Modal wide open onClose={onClose} title="Edit vendor email" subtitle="Once you edit the subject or body, the system never regenerates this draft; if the findings change it is flagged as stale instead."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={save.isPending} disabled={!Object.keys(payload).length} onClick={() => save.mutate(undefined)}>Save draft</Button></>}>
      <div className="space-y-3">
        <Field label="Recipient"><Input type="email" value={recipient} onChange={(e) => setRecipient(e.target.value)} placeholder="accounts@vendor.example" /></Field>
        <Field label="Subject"><Input value={subject} onChange={(e) => setSubject(e.target.value)} /></Field>
        <Field label="Body"><Textarea rows={14} value={body} onChange={(e) => setBody(e.target.value)} className="font-mono text-[12.5px]" /></Field>
      </div>
    </Modal>
  )
}
