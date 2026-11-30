/* Replay of a run's recorded stages at a readable pace (fast stages arrive together in the 0.5 s stream). */
import type { StageState } from './types'

const TERMINAL = ['passed', 'warning', 'failed', 'skipped']
export const isTerminalStatus = (s: string | undefined) => !!s && TERMINAL.includes(s)

/** Next replay move from `cursor`: advance after `delayMs`, finish (`next: null`), or wait (null).
    While the run is going, a stage is revealed only once it has finished. Once the run is over, a stage
    still 'pending' never ran (e.g. the job failed earlier) and is passed over quickly. */
export function replayStep(stages: StageState[], cursor: number | null, done: boolean, stepMs = 320):
  { next: number | null; delayMs: number } | null {
  if (cursor === null || !stages.length) return null
  if (cursor >= stages.length) return { next: null, delayMs: 0 }
  const st = stages[cursor]?.status
  if (isTerminalStatus(st)) return { next: cursor + 1, delayMs: stepMs }
  if (done) return { next: cursor + 1, delayMs: 60 }
  return null
}
