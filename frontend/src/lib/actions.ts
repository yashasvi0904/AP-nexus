/* One way to run a state-changing action: success → toast + refresh; 409 → the invoice changed under
   the reviewer (another action won, or new findings appeared) → explain, refresh the invoice, keep the
   reviewer on the page; 403 → the backend refused the role/authority. */
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useToast } from '../components/ui'
import { ApiError } from './api'

const STATIC = new Set(['rules', 'personas', 'me', 'samples'])

export function useRefreshAll() {
  const qc = useQueryClient()
  return () => qc.invalidateQueries({ predicate: (q) => !STATIC.has(String(q.queryKey[0])) })
}

export function useAction<TVars, TResult = unknown>(
  fn: (vars: TVars) => Promise<TResult>,
  opts: { success: string | ((r: TResult) => string); successBody?: (r: TResult) => string | undefined; onSuccess?: (r: TResult) => void; onConflict?: () => void },
) {
  const toast = useToast()
  const refresh = useRefreshAll()
  return useMutation<TResult, unknown, TVars>({
    mutationFn: fn,
    onSuccess: (r) => {
      toast({ tone: 'good', title: typeof opts.success === 'function' ? opts.success(r) : opts.success, body: opts.successBody?.(r) })
      refresh()
      opts.onSuccess?.(r)
    },
    onError: (e) => {
      if (e instanceof ApiError && e.status === 409) {
        toast({ tone: 'warn', title: 'The invoice changed — refreshed with the latest state', body: e.message })
        refresh()
        opts.onConflict?.()
      } else if (e instanceof ApiError && e.status === 403) {
        toast({ tone: 'bad', title: 'Not permitted', body: e.message })
      } else if (e instanceof ApiError && (e.status === 400 || e.status === 422)) {
        toast({ tone: 'bad', title: 'Please check the input', body: e.message })
      } else {
        toast({ tone: 'bad', title: 'Action failed', body: e instanceof Error ? e.message : String(e) })
      }
    },
  })
}
