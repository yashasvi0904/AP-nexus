/* Who is using the UI. The token goes to the backend on every call; the role here only decides which
   buttons are shown — the backend re-checks every permission (and 403s anything not allowed). */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react'
import { api, getToken, setToken } from './api'
import { roleCan, type Action } from './permissions'
import type { Persona, User } from './types'

interface Session {
  user: User | null
  loading: boolean
  error: unknown
  personas: Persona[]
  signIn: (token: string) => void
  signOut: () => void
  can: (action: Action) => boolean
}

const Ctx = createContext<Session | null>(null)

export function SessionProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient()
  // The token is React state: switching persona re-renders, so 'me' (keyed by token) is fetched for the new user.
  const [token, setTok] = useState<string | null>(getToken)
  const me = useQuery({ queryKey: ['me', token], queryFn: () => api.get<User>('/me'), retry: false })
  const personas = useQuery({
    queryKey: ['personas'],
    queryFn: () => api.get<{ items: Persona[] }>('/dev/personas').then((r) => r.items),
    retry: false,
    staleTime: Infinity,
  })

  const signIn = useCallback((next: string) => {
    setToken(next)
    qc.removeQueries({ predicate: (q) => q.queryKey[0] !== 'personas' }) // nothing fetched as the previous user survives
    setTok(next)
  }, [qc])
  const signOut = useCallback(() => {
    setToken(null)
    qc.removeQueries({ predicate: (q) => q.queryKey[0] !== 'personas' })
    setTok(null)
  }, [qc])

  const value = useMemo<Session>(() => ({
    user: me.data ?? null,
    loading: me.isLoading,
    error: me.error,
    personas: personas.data ?? [],
    signIn,
    signOut,
    can: (a: Action) => roleCan(me.data?.role, a),
  }), [me.data, me.isLoading, me.error, personas.data, signIn, signOut])

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export function useSession(): Session {
  const s = useContext(Ctx)
  if (!s) throw new Error('useSession outside SessionProvider')
  return s
}

export const ROLE_LABEL: Record<User['role'], string> = {
  admin: 'Administrator', ap_clerk: 'AP clerk', reviewer: 'Reviewer', viewer: 'Viewer (read-only)',
}
