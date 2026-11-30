import type { ReviewTask } from './types'

/** Review-queue order: numeric priority rank (1 = most urgent), then oldest first, then id. Never alphabetical. */
export function sortTasks<T extends Pick<ReviewTask, 'priority_rank' | 'created_at' | 'id'>>(items: T[]): T[] {
  return [...items].sort((a, b) =>
    (a.priority_rank ?? 3) - (b.priority_rank ?? 3) || String(a.created_at).localeCompare(String(b.created_at)) || a.id - b.id)
}
