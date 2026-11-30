import { BrainCircuit, CheckCircle2, Copy, MessageSquareText, PencilLine, PlayCircle, RefreshCw, RotateCcw, XCircle } from 'lucide-react'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAction } from '../lib/actions'
import { api } from '../lib/api'
import { inr } from '../lib/format'
import { useSession } from '../lib/session'
import type { Check, Decision, InvoiceDetail } from '../lib/types'
import { Button, CodeChip, Field, Input, Modal, Textarea, categoryInfo, ruleOf, useRules } from './ui'

type Kind = 'approve' | 'reject' | 'info' | 'correct' | 'notdup' | 'memory' | 'release' | null

/** Fields the backend accepts for correction (it validates and refuses anything else). */
const EDITABLE: { key: string; label: string; col: keyof InvoiceDetail['invoice'] | null }[] = [
  { key: 'invoice_number', label: 'Invoice number', col: 'invoice_number' },
  { key: 'invoice_date', label: 'Invoice date (YYYY-MM-DD or DD-MM-YYYY)', col: 'invoice_date' },
  { key: 'due_date', label: 'Due date', col: 'due_date' },
  { key: 'po_number', label: 'PO number', col: 'po_number' },
  { key: 'vendor_gstin', label: 'Vendor GSTIN', col: 'vendor_gstin' },
  { key: 'vendor_name', label: 'Vendor name', col: 'vendor_name' },
  { key: 'buyer_gstin', label: 'Buyer GSTIN', col: null },
  { key: 'place_of_supply', label: 'Place of supply (state code)', col: 'place_of_supply' },
  { key: 'taxable_value', label: 'Taxable value', col: 'taxable_value' },
  { key: 'cgst', label: 'CGST', col: 'cgst' },
  { key: 'sgst', label: 'SGST', col: 'sgst' },
  { key: 'igst', label: 'IGST', col: 'igst' },
  { key: 'grand_total', label: 'Grand total', col: 'grand_total' },
]

export function ReviewActions({ detail, decision, taskId, holdTaskId = null }: { detail: InvoiceDetail; decision: Decision | undefined; taskId: number | null; holdTaskId?: number | null }) {
  const { can, user } = useSession()
  const nav = useNavigate()
  const rules = useRules()
  const [open, setOpen] = useState<Kind>(null)
  const inv = detail.invoice
  const codes = decision?.codes ?? inv.decision_codes
  const pending = inv.status === 'PENDING'
  const blockers = codes.filter((c) => ruleOf(rules.data, c).category !== 'overridable')
  const priceCheck = detail.checks.find((c) => c.finding === 'PRICE_VARIANCE' && !c.resolved_by && c.result !== 'pass')
  const close = () => setOpen(null)

  const redecide = useAction(() => api.post<{ status: string }>(`/invoices/${inv.id}/decision`), { success: (r) => `Re-decided: ${r.status}` })
  const reprocess = useAction(() => api.post<{ job_id: string }>(`/invoices/${inv.id}/retry-extraction`, { reason: 'Re-process requested from invoice view' }),
    { success: 'Re-processing started', onSuccess: (r) => nav(`/runs/${r.job_id}`) })

  if (!user) return null
  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        {pending && can('review') && taskId && (
          <>
            <Button variant="success" icon={<CheckCircle2 className="size-4" />} onClick={() => setOpen('approve')}>Approve</Button>
            <Button variant="danger" icon={<XCircle className="size-4" />} onClick={() => setOpen('reject')}>Reject</Button>
          </>
        )}
        {pending && can('request_info') && taskId && <Button icon={<MessageSquareText className="size-4" />} onClick={() => setOpen('info')}>Request information</Button>}
        {pending && can('correct') && taskId && detail.extraction && <Button icon={<PencilLine className="size-4" />} onClick={() => setOpen('correct')}>Correct fields</Button>}
        {pending && can('review') && codes.includes('DUPLICATE_PROBABLE') && <Button icon={<Copy className="size-4" />} onClick={() => setOpen('notdup')}>Not a duplicate</Button>}
        {pending && can('memory_write') && priceCheck && <Button icon={<BrainCircuit className="size-4" />} onClick={() => setOpen('memory')}>Save price resolution</Button>}
        {pending && can('review') && <Button variant="ghost" icon={<RefreshCw className="size-4" />} loading={redecide.isPending} onClick={() => redecide.mutate(undefined)} title="Re-apply the decision rules to current evidence">Re-decide</Button>}
        {holdTaskId && can('review') && <Button variant="primary" icon={<PlayCircle className="size-4" />} onClick={() => setOpen('release')}>Release payment hold</Button>}
        {can('reprocess') && inv.status === 'PENDING' && (
          <Button variant="ghost" icon={<RotateCcw className="size-4" />} loading={reprocess.isPending} onClick={() => reprocess.mutate(undefined)} title="Run the whole pipeline again on the original document">Re-process</Button>
        )}
      </div>

      {open === 'approve' && taskId && <ApproveModal onClose={close} taskId={taskId} codes={codes} blockers={blockers} total={inv.grand_total} limit={user.approval_limit} isAdmin={user.role === 'admin'} />}
      {open === 'reject' && taskId && <ReasonModal onClose={close} title="Reject invoice" verb="Reject" danger
        hint="Releases the PO reservation, exception-memory uses and the duplicate-detection key. A rejection email draft is prepared for your review — nothing is sent automatically."
        submit={(reason) => api.post(`/reviews/${taskId}/reject`, { reason })} success="Invoice rejected" />}
      {open === 'info' && taskId && <ReasonModal onClose={close} title="Request information from the vendor" verb="Add to vendor draft" field="message"
        hint="Your message is added to the vendor email draft (kept even if the decision is recomputed). The task moves to 'in progress'."
        submit={(message) => api.post(`/reviews/${taskId}/request-information`, { message })} success="Information request added to the vendor draft" />}
      {open === 'notdup' && <ReasonModal onClose={close} title="Confirm this is not a duplicate" verb="Confirm not a duplicate"
        hint="The PO balance is then reserved (if available) and the decision engine re-decides from the updated evidence."
        submit={(reason) => api.post(`/invoices/${inv.id}/confirm-not-duplicate`, { reason })} success="Duplicate cleared — invoice re-decided" />}
      {open === 'correct' && taskId && <CorrectModal onClose={close} taskId={taskId} detail={detail} />}
      {open === 'memory' && priceCheck && <MemoryModal onClose={close} invoiceId={inv.id} check={priceCheck} />}
      {open === 'release' && holdTaskId && <ReasonModal onClose={close} title="Release the payment hold" verb="Release hold"
        hint="The approval relied on an exception-memory record that was revoked afterwards. Release only if the invoice may still be paid (e.g. the signed amendment was received). Your approval limit must cover the amount; the release is recorded. Leaving the hold in place keeps it out of payment."
        submit={(reason) => api.post(`/reviews/${holdTaskId}/release-hold`, { reason })} success="Payment hold released" />}
    </>
  )
}

function ApproveModal({ onClose, taskId, codes, blockers, total, limit, isAdmin }: {
  onClose: () => void; taskId: number; codes: string[]; blockers: string[]; total: string | null; limit: string | null; isAdmin: boolean
}) {
  const [reason, setReason] = useState('')
  const approve = useAction(
    () => api.post<{ status: string; overridden: string[] }>(`/reviews/${taskId}/approve`, { reason, expected_codes: codes }),
    { success: 'Invoice approved', successBody: (r) => r.overridden?.length ? `Accepted with reason: ${r.overridden.join(', ')}` : undefined, onSuccess: onClose, onConflict: onClose },
  )
  return (
    <Modal open onClose={onClose} title="Approve invoice" subtitle="Your approval accepts exactly the findings listed below; if anything new appears before it is applied, it is refused."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="success" loading={approve.isPending} disabled={reason.trim().length < 5 || blockers.length > 0} onClick={() => approve.mutate(undefined)}>Approve for payment</Button></>}>
      <div className="space-y-4">
        <div>
          <p className="mb-2 text-[12px] font-semibold uppercase tracking-wide text-ink-3">Findings you are accepting</p>
          {codes.length ? <ul className="space-y-1.5">{codes.map((c) => <li key={c}><FindingLine code={c} /></li>)}</ul> : <p className="text-[13px] text-ink-2">None — every check passed or was resolved.</p>}
        </div>
        {blockers.length > 0 && (
          <p className="rounded-md bg-serious-soft px-3 py-2 text-[13px] text-serious-ink">
            Approval is not possible while blocking findings are open ({blockers.join(', ')}). Fix the data or document first (correct fields, re-process, or reject).
          </p>
        )}
        <p className="text-[13px] text-ink-2">Invoice total <span className="font-medium text-ink num">{inr(total)}</span> · your approval limit <span className="font-medium text-ink num">{isAdmin ? 'administrator' : inr(limit)}</span>. The server checks your authority and refuses (and audits) anything above it.</p>
        <Field label="Reason (recorded with your decision)"><Textarea rows={3} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Price increase per contract amendment CA-2026-014" /></Field>
      </div>
    </Modal>
  )
}

function FindingLine({ code }: { code: string }) {
  const rules = useRules()
  const r = ruleOf(rules.data, code)
  return <span className="flex flex-wrap items-center gap-2 text-[13px]"><CodeChip code={code} /><span className="text-ink-3">{categoryInfo(r.category).label}</span></span>
}

function ReasonModal({ onClose, title, verb, hint, submit, success, danger, field = 'reason' }: {
  onClose: () => void; title: string; verb: string; hint: string; submit: (text: string) => Promise<unknown>; success: string; danger?: boolean; field?: string
}) {
  const [text, setText] = useState('')
  const act = useAction(() => submit(text), { success, onSuccess: onClose, onConflict: onClose })
  return (
    <Modal open onClose={onClose} title={title} subtitle={hint}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant={danger ? 'danger' : 'primary'} loading={act.isPending} disabled={text.trim().length < 5} onClick={() => act.mutate(undefined)}>{verb}</Button></>}>
      <Field label={field === 'message' ? 'Message to the vendor' : 'Reason (recorded in the audit trail)'}>
        <Textarea rows={4} value={text} onChange={(e) => setText(e.target.value)} autoFocus />
      </Field>
    </Modal>
  )
}

function CorrectModal({ onClose, taskId, detail }: { onClose: () => void; taskId: number; detail: InvoiceDetail }) {
  const initial = Object.fromEntries(EDITABLE.map((f) => [f.key, String((f.col ? detail.invoice[f.col] : detail.extraction?.fields?.[f.key]?.value) ?? '')]))
  const [values, setValues] = useState<Record<string, string>>(initial)
  const [reason, setReason] = useState('')
  const changed = Object.fromEntries(Object.entries(values).filter(([k, v]) => v.trim() !== initial[k] && v.trim() !== ''))
  const act = useAction(() => api.post<{ status: string }>(`/reviews/${taskId}/correct-fields`, { corrections: changed, reason }),
    { success: (r) => `Corrections applied — re-evaluated: ${r.status}`, successBody: () => 'Every check ran again as a new evidence run; the previous evidence is kept.', onSuccess: onClose, onConflict: onClose })
  return (
    <Modal wide open onClose={onClose} title="Correct extracted fields" subtitle="Only changed fields are sent. Each value is validated; the before/after is recorded and every check runs again."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={act.isPending} disabled={!Object.keys(changed).length || reason.trim().length < 5} onClick={() => act.mutate(undefined)}>Apply {Object.keys(changed).length || ''} correction(s) & re-evaluate</Button></>}>
      <div className="grid gap-3 sm:grid-cols-2">
        {EDITABLE.map((f) => {
          const fv = detail.extraction?.fields?.[f.key]
          return (
            <Field key={f.key} label={f.label} hint={fv ? `extracted: ${fv.value ?? '—'} (${fv.status}${fv.confidence ? `, ${Math.round(fv.confidence * 100)}%` : ''})` : undefined}>
              <Input value={values[f.key]} onChange={(e) => setValues({ ...values, [f.key]: e.target.value })} className={values[f.key].trim() !== initial[f.key] ? 'border-accent ring-2 ring-accent/15' : ''} />
            </Field>
          )
        })}
      </div>
      <div className="mt-4"><Field label="Reason / source of the correct value"><Textarea rows={2} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Confirmed with vendor by email on 27 Nov" /></Field></div>
    </Modal>
  )
}

function MemoryModal({ onClose, invoiceId, check }: { onClose: () => void; invoiceId: number; check: Check }) {
  const [f, setF] = useState({ reason: '', contract_reference: '', reusable: false, valid_to: '', max_unit_price: '', max_quantity: '', max_variance_value: '', restrict_to_po: false })
  const act = useAction(() => api.post<{ label: string }>('/exceptions', {
    invoice_id: invoiceId, check_id: check.id, reason: f.reason, contract_reference: f.contract_reference || null, reusable: f.reusable,
    valid_to: f.valid_to || null, max_unit_price: f.max_unit_price || null, max_quantity: f.max_quantity || null,
    max_variance_value: f.max_variance_value || null, restrict_to_po: f.restrict_to_po,
  }), { success: (r) => `Saved as ${r.label}`, successBody: () => 'Future invoices within this scope can reuse it — only within its guardrails.', onSuccess: onClose })
  return (
    <Modal wide open onClose={onClose} title="Save this price resolution to exception memory"
      subtitle="Scoped to this vendor and product. It never covers duplicates, tax, vendor or quantity issues. Your approval limit bounds the exposure (403 otherwise)."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={act.isPending} disabled={f.reason.trim().length < 10} onClick={() => act.mutate(undefined)}>Save resolution</Button></>}>
      <p className="mb-3 rounded-md bg-surface-2 px-3 py-2 text-[13px] text-ink-2">{check.message}</p>
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="sm:col-span-2"><Field label="Reason (min. 10 characters)"><Textarea rows={2} value={f.reason} onChange={(e) => setF({ ...f, reason: e.target.value })} /></Field></div>
        <Field label="Contract reference"><Input value={f.contract_reference} onChange={(e) => setF({ ...f, contract_reference: e.target.value })} placeholder="CA-2026-014" /></Field>
        <Field label="Valid until" hint="Default validity applies if empty (max 2 years)"><Input type="date" value={f.valid_to} onChange={(e) => setF({ ...f, valid_to: e.target.value })} /></Field>
        <Field label="Price ceiling" hint="≤ the price reviewed; defaults to it"><Input inputMode="decimal" value={f.max_unit_price} onChange={(e) => setF({ ...f, max_unit_price: e.target.value })} /></Field>
        <Field label="Quantity cap (all invoices)"><Input inputMode="decimal" value={f.max_quantity} onChange={(e) => setF({ ...f, max_quantity: e.target.value })} /></Field>
        <Field label="Variance value cap (₹ above PO price)"><Input inputMode="decimal" value={f.max_variance_value} onChange={(e) => setF({ ...f, max_variance_value: e.target.value })} /></Field>
        <div className="flex flex-col justify-end gap-2 text-[13px] text-ink-2">
          <label className="flex items-center gap-2"><input type="checkbox" checked={f.reusable} onChange={(e) => setF({ ...f, reusable: e.target.checked })} className="size-4" />Reusable on future invoices (explicit opt-in)</label>
          <label className="flex items-center gap-2"><input type="checkbox" checked={f.restrict_to_po} onChange={(e) => setF({ ...f, restrict_to_po: e.target.checked })} className="size-4" />Only on this PO</label>
        </div>
      </div>
    </Modal>
  )
}
