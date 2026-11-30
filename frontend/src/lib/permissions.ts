import type { User } from './types'

export type Action = 'upload' | 'review' | 'correct' | 'request_info' | 'edit_draft' | 'approve_draft' | 'memory_write' | 'admin' | 'reprocess'

/** Which buttons a role sees. Mirrors the backend's require_roles(); the backend still re-checks every call. */
export const RULES: Record<Action, User['role'][]> = {
  upload: ['admin', 'ap_clerk', 'reviewer'],
  review: ['admin', 'reviewer'],
  correct: ['admin', 'reviewer'],
  request_info: ['admin', 'reviewer', 'ap_clerk'],
  edit_draft: ['admin', 'reviewer', 'ap_clerk'],
  approve_draft: ['admin', 'reviewer'],
  memory_write: ['admin', 'reviewer'],
  admin: ['admin'],
  reprocess: ['admin', 'reviewer', 'ap_clerk'],
}

export function roleCan(role: User['role'] | undefined | null, action: Action): boolean {
  return !!role && RULES[action].includes(role)
}
