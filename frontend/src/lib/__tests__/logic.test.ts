/* Unit tests for the UI's critical pure logic: ordering, permissions, replay, CSV safety, display formatting. */
import { describe, expect, it } from 'vitest'
import { csvCell, toCsv } from '../csv'
import { date, inr, inrCompact, parseTs, show } from '../format'
import { roleCan } from '../permissions'
import { replayStep } from '../replay'
import { sortTasks } from '../tasks'
import type { StageState } from '../types'

describe('sortTasks — review queue order', () => {
  const t = (id: number, priority_rank: number, created_at: string) => ({ id, priority_rank, created_at })
  it('orders by numeric priority: high (1) before medium (2) before low (3) — not alphabetically', () => {
    const out = sortTasks([t(1, 3, '2026-11-01'), t(2, 2, '2026-11-01'), t(3, 1, '2026-11-05'), t(4, 2, '2026-10-01')])
    expect(out.map((x) => x.priority_rank)).toEqual([1, 2, 2, 3])
  })
  it('within a priority, oldest first, then id (stable for equal timestamps)', () => {
    const out = sortTasks([t(9, 2, '2026-11-02'), t(5, 2, '2026-11-01'), t(7, 2, '2026-11-01')])
    expect(out.map((x) => x.id)).toEqual([5, 7, 9])
  })
  it('does not mutate the input', () => {
    const input = [t(1, 3, 'a'), t(2, 1, 'a')]
    sortTasks(input)
    expect(input.map((x) => x.id)).toEqual([1, 2])
  })
})

describe('roleCan — which actions a role is shown (backend re-checks)', () => {
  it('viewer cannot upload, review, approve drafts or administer', () => {
    for (const a of ['upload', 'review', 'approve_draft', 'admin', 'memory_write'] as const) expect(roleCan('viewer', a)).toBe(false)
  })
  it('AP clerk can upload and request information but not approve', () => {
    expect(roleCan('ap_clerk', 'upload')).toBe(true)
    expect(roleCan('ap_clerk', 'request_info')).toBe(true)
    expect(roleCan('ap_clerk', 'review')).toBe(false)
    expect(roleCan('ap_clerk', 'approve_draft')).toBe(false)
  })
  it('reviewer reviews but is not an administrator; nobody signed in can do nothing', () => {
    expect(roleCan('reviewer', 'review')).toBe(true)
    expect(roleCan('reviewer', 'admin')).toBe(false)
    expect(roleCan(null, 'upload')).toBe(false)
  })
})

describe('replayStep — revealing a run stage by stage', () => {
  const st = (status: string): StageState => ({ key: status + Math.random(), label: status, status: status as StageState['status'] })
  it('advances past finished stages at the readable pace', () => {
    expect(replayStep([st('passed'), st('passed')], 0, false, 320)).toEqual({ next: 1, delayMs: 320 })
  })
  it('waits on a stage that is still running or pending while the run is in progress', () => {
    expect(replayStep([st('passed'), st('running')], 1, false)).toBeNull()
    expect(replayStep([st('passed'), st('pending')], 1, false)).toBeNull()
  })
  it('does NOT stall on stages that never ran once the run is over (job failed earlier)', () => {
    expect(replayStep([st('failed'), st('pending'), st('pending')], 1, true)).toEqual({ next: 2, delayMs: 60 })
  })
  it('finishes at the end; does nothing when replay is off', () => {
    expect(replayStep([st('passed')], 1, true)).toEqual({ next: null, delayMs: 0 })
    expect(replayStep([st('passed')], null, true)).toBeNull()
  })
})

describe('CSV export — formula injection is neutralised', () => {
  it('prefixes cells that a spreadsheet would execute', () => {
    expect(csvCell('=HYPERLINK("http://x","y")')).toBe(`"'=HYPERLINK(""http://x"",""y"")"`)
    expect(csvCell('+1+1')).toBe("'+1+1")
    expect(csvCell('@SUM(A1)')).toBe("'@SUM(A1)")
    expect(csvCell('-cmd')).toBe("'-cmd")
  })
  it('leaves real numbers (incl. negative round-off) and ordinary text alone', () => {
    expect(csvCell('-0.50')).toBe('-0.50')
    expect(csvCell('84134.00')).toBe('84134.00')
    expect(csvCell('Sahyadri Office Supplies')).toBe('Sahyadri Office Supplies')
  })
  it('quotes commas, quotes and newlines; joins arrays; builds a header row', () => {
    expect(csvCell('a, b')).toBe('"a, b"')
    expect(csvCell(['PRICE_VARIANCE', 'HSN_UNKNOWN'])).toBe('PRICE_VARIANCE; HSN_UNKNOWN')
    expect(toCsv([{ a: 1, b: null }])).toBe('a,b\n1,')
  })
})

describe('formatting — display only, never arithmetic', () => {
  it('formats decimal strings as Indian rupees', () => {
    expect(inr('8413400.5')).toBe('₹84,13,400.50')
    expect(inr(null)).toBe('—')
    expect(inrCompact('1214000')).toBe('₹12.14 L')
  })
  it('treats naive backend timestamps as UTC and plain dates as calendar dates', () => {
    expect(parseTs('2026-11-28T07:18:06')?.toISOString()).toBe('2026-11-28T07:18:06.000Z')
    expect(date('2026-11-14')).toContain('2026')
    expect(date('2026-11-14')).toMatch(/14/)
  })
  it('renders object evidence (e.g. a GST breakdown) as text instead of crashing', () => {
    expect(show({ cgst: '900.00', sgst: '900.00', igst: null })).toBe('cgst 900.00 · sgst 900.00')
    expect(show(null)).toBe('—')
    expect(show(['a', 'b'])).toBe('a, b')
  })
})
