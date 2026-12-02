/* Unit tests for following a run (stream → polling → reconnect) and for the SSE parser and API errors. */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, api, request, streamEvents } from '../api'
import { followRun, isTransient, type Connection } from '../live'
import type { JobSnapshot } from '../types'

const snap = (status: string): JobSnapshot => ({ job: { id: 'j', document_id: 1, status, current_stage: null, stages: [], error: null, created_at: '', started_at: null, finished_at: null }, invoices: [], events: [] })
const noSleep = () => Promise.resolve()

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

describe('isTransient', () => {
  it('retries network errors and 5xx, not 4xx', () => {
    expect(isTransient(new TypeError('Failed to fetch'))).toBe(true)
    expect(isTransient(new ApiError(503, 'down'))).toBe(true)
    expect(isTransient(new ApiError(404, 'Job not found'))).toBe(false)
    expect(isTransient(new ApiError(403, 'no'))).toBe(false)
  })
})

describe('followRun', () => {
  it('finishes from the stream alone when the run completes while streaming', async () => {
    const seen: string[] = []
    const snapshot = vi.fn()
    await followRun({
      stream: async (on) => { on(snap('running')); on(snap('completed')) },
      snapshot, onSnapshot: (s) => seen.push(s.job.status), onConnection: () => {}, sleep: noSleep,
    }, new AbortController().signal)
    expect(seen).toEqual(['running', 'completed'])
    expect(snapshot).not.toHaveBeenCalled()
  })

  it('server restart: stream breaks, polls through the outage ("reconnecting"), then finishes', async () => {
    const states: Connection[] = []
    const replies: (JobSnapshot | Error)[] = [new TypeError('Failed to fetch'), new TypeError('Failed to fetch'), new ApiError(502, 'bad gateway'), snap('failed')]
    let last = ''
    await followRun({
      stream: async (on) => { on(snap('running')); throw new TypeError('network error') },
      snapshot: async () => { const r = replies.shift()!; if (r instanceof Error) throw r; return r },
      onSnapshot: (s) => { last = s.job.status },
      onConnection: (c) => states.push(c), sleep: noSleep,
    }, new AbortController().signal)
    expect(states).toContain('reconnecting')
    expect(last).toBe('failed') // startup recovery marked the interrupted run; the view shows it without a reload
  })

  it('a permanent error (unknown job) is reported, not retried forever', async () => {
    await expect(followRun({
      stream: async () => { throw new ApiError(404, 'Job not found') },
      snapshot: vi.fn(), onSnapshot: () => {}, onConnection: () => {}, sleep: noSleep,
    }, new AbortController().signal)).rejects.toThrow('Job not found')
  })

  it('gives up after the outage limit', async () => {
    let t = 0
    await expect(followRun({
      stream: async () => { throw new TypeError('Failed to fetch') },
      snapshot: async () => { t += 10_000; throw new TypeError('Failed to fetch') },
      onSnapshot: () => {}, onConnection: () => {}, sleep: noSleep, now: () => t, maxDownMs: 30_000,
    }, new AbortController().signal)).rejects.toThrow('Failed to fetch')
  })

  it('a silent stream (no data, no heartbeat) is treated as dead and polling takes over', async () => {
    vi.useFakeTimers()
    const states: Connection[] = []
    const done = followRun({
      // never sends anything and never errors — like a connection that silently dropped
      stream: (_on, signal) => new Promise<void>((_, reject) => signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))),
      snapshot: async () => snap('completed'),
      onSnapshot: () => {}, onConnection: (c) => states.push(c), sleep: noSleep, stallMs: 12_000,
    }, new AbortController().signal)
    await vi.advanceTimersByTimeAsync(12_001)
    await done
    expect(states).toEqual(['connecting', 'polling', 'polling'])
  })

  it('heartbeats keep a quiet stream alive (no false reconnect)', async () => {
    vi.useFakeTimers()
    const snapshot = vi.fn()
    const done = followRun({
      stream: async (on, _signal, activity) => {
        for (let i = 0; i < 5; i++) { await vi.advanceTimersByTimeAsync(5_000); activity() } // 25 s of heartbeats only
        on(snap('completed'))
      },
      snapshot, onSnapshot: () => {}, onConnection: () => {}, sleep: noSleep, stallMs: 12_000,
    }, new AbortController().signal)
    await done
    expect(snapshot).not.toHaveBeenCalled()
  })
})

describe('streamEvents — SSE parsing over fetch', () => {
  it('parses events split across chunks, skips heartbeats, reports activity', async () => {
    const enc = new TextEncoder()
    const chunks = [': keepalive\n\n', 'event: snapshot\ndata: {"a"', ':1}\n\nevent: done\ndata: {}\n\n']
    const body = new ReadableStream({ start(c) { chunks.forEach((x) => c.enqueue(enc.encode(x))); c.close() } })
    vi.stubGlobal('fetch', vi.fn(async () => new Response(body, { status: 200 })))
    const events: [string, unknown][] = []
    let activity = 0
    await streamEvents('/jobs/x/events', (e, d) => events.push([e, d]), new AbortController().signal, () => activity++)
    expect(events).toEqual([['snapshot', { a: 1 }], ['done', {}]])
    expect(activity).toBe(3)
  })
})

describe('request — API errors keep their status (409 handling depends on it)', () => {
  it('raises ApiError with the server detail', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: 'Only PENDING invoices can be approved (this one is REJECTED)' }), { status: 409 })))
    const err = (await request('POST', '/reviews/1/approve', { reason: 'x' }).catch((e: unknown) => e)) as ApiError
    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(409)
    expect(err.isConflict).toBe(true)
    expect(err.message).toContain('REJECTED')
  })

  it('does not treat a failed CSV import as a successful form upload', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: 'Vendor CSV row 2: invalid GSTIN' }), { status: 422 })))
    const form = new FormData()
    form.append('vendors_file', new Blob(['vendor_code,legal_name,state_code']), 'vendors.csv')
    await expect(api.uploadStrict('/master-data/import', form)).rejects.toMatchObject({
      status: 422, message: 'Vendor CSV row 2: invalid GSTIN',
    })
  })
})
