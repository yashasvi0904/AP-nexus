import { Plus, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { Badge, Button, Card, Field, Input, Modal } from './ui'
import { useAction } from '../lib/actions'
import { api } from '../lib/api'
import type { InvoiceDetail } from '../lib/types'

interface OnboardLine {
  line_no: number
  item_code: string
  description: string
  hsn_sac: string
  quantity: string
  uom: string
  unit_price: string
  gst_rate: string
}

interface OnboardValues {
  vendor_code: string
  legal_name: string
  trade_name: string
  gstin: string
  state_code: string
  email: string
  po_number: string
  po_date: string
  currency: string
  taxable_total: string
  place_of_supply: string
  payment_terms: string
  items: OnboardLine[]
}

type CreatedMasterData = { vendor_code: string; po_number: string; message: string }

function initialValues(detail: InvoiceDetail): OnboardValues {
  const inv = detail.invoice
  const fields = detail.extraction?.fields ?? {}
  const fieldValue = (key: string) => fields[key]?.value ?? ''
  const extracted = detail.extraction?.line_items ?? []
  const items: OnboardLine[] = extracted.length
    ? extracted.map((line) => ({
      line_no: line.line_no, item_code: line.item_code ?? '', description: line.description ?? '',
      hsn_sac: line.hsn_sac ?? '', quantity: line.quantity ?? '', uom: line.uom ?? 'NOS',
      unit_price: line.unit_price ?? '', gst_rate: line.gst_rate ?? '',
    }))
    : detail.line_items.map((line) => ({
      line_no: line.line_no, item_code: '', description: line.description ?? '', hsn_sac: line.hsn_sac ?? '',
      quantity: line.quantity ?? '', uom: line.uom ?? 'NOS', unit_price: line.unit_price ?? '', gst_rate: '',
    }))
  const calculatedTotal = items.reduce((sum, line) => sum + Number(line.quantity || 0) * Number(line.unit_price || 0), 0)
  const gstin = inv.vendor_gstin ?? fieldValue('vendor_gstin')
  return {
    vendor_code: `ONB-${inv.id}`, legal_name: inv.vendor_name ?? fieldValue('vendor_name'),
    trade_name: '', gstin, state_code: gstin.slice(0, 2),
    email: '', po_number: inv.po_number ?? `NEW-PO-${inv.id}`,
    po_date: inv.invoice_date ?? new Date().toISOString().slice(0, 10), currency: inv.currency ?? 'INR',
    taxable_total: inv.taxable_value ?? (calculatedTotal ? calculatedTotal.toFixed(2) : ''),
    place_of_supply: inv.place_of_supply ?? '', payment_terms: '',
    items: items.length ? items : [{ line_no: 1, item_code: '', description: '', hsn_sac: '', quantity: '', uom: 'NOS', unit_price: '', gst_rate: '' }],
  }
}

export function MasterDataOnboard({ detail, onClose }: { detail: InvoiceDetail; onClose: () => void }) {
  const [values, setValues] = useState(() => initialValues(detail))
  const save = useAction((body: OnboardValues) => api.post<CreatedMasterData>(`/master-data/onboard/${detail.invoice.id}`, body), {
    success: (r) => `Created ${r.vendor_code} and ${r.po_number}`,
    successBody: (r) => r.message,
    onSuccess: onClose,
  })

  function set<K extends keyof OnboardValues>(key: K, value: OnboardValues[K]) {
    setValues((current) => ({ ...current, [key]: value }))
  }
  function updateLine(index: number, key: keyof OnboardLine, value: string) {
    setValues((current) => ({
      ...current,
      items: current.items.map((line, i) => i === index ? { ...line, [key]: key === 'line_no' ? Number(value) : value } : line),
    }))
  }

  const canSubmit = values.vendor_code.trim() && values.legal_name.trim() && values.gstin.trim().length === 15
    && values.state_code.trim().length === 2 && values.po_number.trim() && values.po_date
    && values.taxable_total && values.place_of_supply.trim().length === 2
    && values.items.every((line) => line.description.trim() && Number(line.quantity) > 0 && line.uom.trim()
      && Number(line.unit_price) >= 0 && line.gst_rate !== '' && Number(line.gst_rate) >= 0 && Number(line.gst_rate) <= 100)

  return (
    <Modal open onClose={onClose} wide title="Create vendor and PO from invoice"
      subtitle={`Prefilled from ${detail.invoice.public_id}; confirm every value against the source before saving.`}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={save.isPending} disabled={!canSubmit} onClick={() => save.mutate(values)}>Create master data</Button></>}>
      <div className="space-y-5">
        <p className="rounded-lg border border-warn/30 bg-warn-soft px-3.5 py-2.5 text-[12.5px] text-warn-ink">
          Invoice extraction is unverified. Saving creates an active vendor and an open PO; it does not mark the invoice approved or create a goods receipt. Import the actual receipt in Settings before expecting a three-way match.
        </p>
        <Card title="Vendor" padded>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Vendor code"><Input maxLength={20} value={values.vendor_code} onChange={(e) => set('vendor_code', e.target.value)} /></Field>
            <Field label="Legal name"><Input maxLength={200} value={values.legal_name} onChange={(e) => set('legal_name', e.target.value)} /></Field>
            <Field label="Trade name"><Input maxLength={200} value={values.trade_name} onChange={(e) => set('trade_name', e.target.value)} /></Field>
            <Field label="GSTIN"><Input maxLength={15} value={values.gstin} onChange={(e) => set('gstin', e.target.value.toUpperCase())} /></Field>
            <Field label="Vendor state code"><Input maxLength={2} value={values.state_code} onChange={(e) => set('state_code', e.target.value)} /></Field>
            <Field label="Email"><Input type="email" maxLength={200} value={values.email} onChange={(e) => set('email', e.target.value)} /></Field>
          </div>
        </Card>
        <Card title="Purchase order" padded>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="PO number"><Input maxLength={40} value={values.po_number} onChange={(e) => set('po_number', e.target.value)} /></Field>
            <Field label="PO date"><Input type="date" value={values.po_date} onChange={(e) => set('po_date', e.target.value)} /></Field>
            <Field label="Taxable total"><Input type="number" min="0.01" step="0.01" value={values.taxable_total} onChange={(e) => set('taxable_total', e.target.value)} /></Field>
            <Field label="Place of supply (state code)"><Input maxLength={2} value={values.place_of_supply} onChange={(e) => set('place_of_supply', e.target.value)} /></Field>
            <Field label="Currency"><Input maxLength={3} value={values.currency} onChange={(e) => set('currency', e.target.value.toUpperCase())} /></Field>
            <Field label="Payment terms"><Input maxLength={100} value={values.payment_terms} onChange={(e) => set('payment_terms', e.target.value)} /></Field>
          </div>
        </Card>
        <Card title="PO lines" actions={<Badge tone="warn">Review extracted values</Badge>} padded={false}>
          <div className="space-y-4 p-4">
            {values.items.map((line, index) => (
              <div key={index} className="rounded-lg border border-line p-3">
                <div className="mb-3 flex items-center justify-between">
                  <p className="text-[12.5px] font-medium text-ink">Line {index + 1}</p>
                  {values.items.length > 1 && <Button size="sm" variant="ghost" aria-label={`Remove line ${index + 1}`} onClick={() => set('items', values.items.filter((_, i) => i !== index))}><Trash2 className="size-3.5" /></Button>}
                </div>
                <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                  <Field label="Description"><Input maxLength={300} value={line.description} onChange={(e) => updateLine(index, 'description', e.target.value)} /></Field>
                  <Field label="Item code"><Input maxLength={40} value={line.item_code} onChange={(e) => updateLine(index, 'item_code', e.target.value)} /></Field>
                  <Field label="HSN/SAC"><Input maxLength={10} value={line.hsn_sac} onChange={(e) => updateLine(index, 'hsn_sac', e.target.value)} /></Field>
                  <Field label="Quantity"><Input type="number" min="0.000001" step="any" value={line.quantity} onChange={(e) => updateLine(index, 'quantity', e.target.value)} /></Field>
                  <Field label="Unit"><Input maxLength={20} value={line.uom} onChange={(e) => updateLine(index, 'uom', e.target.value)} /></Field>
                  <Field label="Unit price"><Input type="number" min="0" step="any" value={line.unit_price} onChange={(e) => updateLine(index, 'unit_price', e.target.value)} /></Field>
                  <Field label="GST rate (%)"><Input type="number" min="0" max="100" step="any" value={line.gst_rate} onChange={(e) => updateLine(index, 'gst_rate', e.target.value)} /></Field>
                </div>
              </div>
            ))}
            <Button size="sm" icon={<Plus className="size-3.5" />} onClick={() => set('items', [...values.items, {
              line_no: Math.max(0, ...values.items.map((line) => line.line_no)) + 1, item_code: '', description: '', hsn_sac: '', quantity: '', uom: 'NOS', unit_price: '', gst_rate: '',
            }])}>Add line</Button>
          </div>
        </Card>
      </div>
    </Modal>
  )
}
