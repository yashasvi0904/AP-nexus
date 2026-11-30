/* Following a processing run: Server-Sent Events first, polling as the fallback, and riding out a server
   restart or a network drop instead of giving up on the first failed request. Pure (all I/O injected) so it
   is unit-tested. */
import { ApiError } from './api'
import type { JobSnapshot } from './types'

export const JOB_DONE = ['completed', 'completed_with_errors', 'failed', 'rejected']
export const isDone = (s: JobSnapshot | null | undefined) => !!s && JOB_DONE.includes(s.job.status)

/** Network failures and 5xx are worth retrying; 4xx (unknown job, no permission) are not. */
export function isTransient(e: unknown): boolean {
  if (e instanceof ApiError) return e.status >= 500 || e.status === 0
  return e instanceof TypeError || (e instanceof Error && /network|fetch|failed to fetch|load failed/i.test(e.message))
}

export type Connection = 'connecting' | 'live' | 'polling' | 'reconnecting'

export interface FollowDeps {
  stream: (onSnapshot: (s: JobSnapshot) => void, signal: AbortSignal, onActivity: () => void) => Promise<void>
  snapshot: () => Promise<JobSnapshot>
  onSnapshot: (s: JobSnapshot) => void
  onConnection: (c: Connection) => void
  sleep?: (ms: number) => Promise<void>
  pollMs?: number
  maxDownMs?: number // give up after this long without any successful contact
  stallMs?: number // a stream silent this long (no data, no heartbeat) is treated as dead
  maxBackoffMs?: number
  now?: () => number
}

/** Follow a run until it finishes. Resolves when done; rejects on a permanent error or a long outage. */
export async function followRun(deps: FollowDeps, signal: AbortSignal): Promise<void> {
  const sleep = deps.sleep ?? ((ms: number) => new Promise<void>((r) => setTimeout(r, ms)))
  const now = deps.now ?? Date.now
  const pollMs = deps.pollMs ?? 1000
  const maxDownMs = deps.maxDownMs ?? 180_000
  const stallMs = deps.stallMs ?? 12_000
  const maxBackoffMs = deps.maxBackoffMs ?? 4000
  let finished = false
  const seen = (s: JobSnapshot) => { deps.onSnapshot(s); if (isDone(s)) finished = true }

  // 1) the live stream, guarded by a watchdog: the server sends a heartbeat every ~5 s, so silence means the
  //    connection is gone (network drop, proxy, sleeping laptop) even if the socket never reports an error
  deps.onConnection('connecting')
  const inner = new AbortController()
  const stopInner = () => inner.abort()
  signal.addEventListener('abort', stopInner)
  let stalled = false
  let timer: ReturnType<typeof setTimeout> | undefined
  const arm = () => { clearTimeout(timer); timer = setTimeout(() => { stalled = true; inner.abort() }, stallMs) }
  arm()
  try {
    await deps.stream((s) => { arm(); deps.onConnection('live'); seen(s) }, inner.signal, arm)
  } catch (e) {
    if (signal.aborted) return
    if (!stalled && !isTransient(e)) throw e
  } finally {
    clearTimeout(timer)
    signal.removeEventListener('abort', stopInner)
  }
  if (finished || signal.aborted) return

  // stream ended or broke before the run finished → poll, tolerating outages
  let lastContact = now()
  let backoff = pollMs
  deps.onConnection('polling')
  while (!signal.aborted) {
    try {
      const s = await deps.snapshot()
      lastContact = now()
      backoff = pollMs
      deps.onConnection('polling')
      seen(s)
      if (finished) return
    } catch (e) {
      if (!isTransient(e)) throw e
      if (now() - lastContact > maxDownMs) throw e
      deps.onConnection('reconnecting')
      backoff = Math.min(backoff * 2, maxBackoffMs)
    }
    await sleep(backoff)
  }
}
