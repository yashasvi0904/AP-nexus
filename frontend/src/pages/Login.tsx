import { KeyRound } from 'lucide-react'
import { useState } from 'react'
import { Button, Field, Input } from '../components/ui'
import { ROLE_LABEL, useSession } from '../lib/session'

/** Shown only when the backend requires authentication (APN_REQUIRE_AUTH=true) or a token was rejected. */
export default function Login({ reason }: { reason?: string }) {
  const { signIn, personas } = useSession()
  const [token, setTok] = useState('')
  return (
    <div className="flex min-h-full items-center justify-center p-6">
      <div className="w-full max-w-md rounded-xl border border-line bg-surface p-7 shadow-sm">
        <div className="mb-6 flex items-center gap-3">
          <img src="/favicon.svg" alt="" className="size-10" />
          <div>
            <h1 className="text-[18px] font-semibold text-ink">AP Nexus</h1>
            <p className="text-[13px] text-ink-3">Sign in to the accounts payable workspace</p>
          </div>
        </div>
        {reason && <p className="mb-4 rounded-lg bg-bad-soft px-3 py-2 text-[13px] text-bad-ink">{reason}</p>}
        <form onSubmit={(e) => { e.preventDefault(); if (token.trim()) signIn(token.trim()) }} className="space-y-3">
          <Field label="Access token" hint="Issued per user; sent as X-User-Token. The server checks every permission.">
            <Input type="password" autoComplete="off" value={token} onChange={(e) => setTok(e.target.value)} placeholder="Paste your token" />
          </Field>
          <Button variant="primary" className="w-full" icon={<KeyRound className="size-4" />} disabled={!token.trim()}>Sign in</Button>
        </form>
        {personas.length > 0 && (
          <div className="mt-6 border-t border-line pt-4">
            <p className="mb-2 text-[12px] text-ink-3">Development personas</p>
            <div className="grid gap-1.5">
              {personas.map((p) => (
                <button key={p.username} onClick={() => signIn(p.token)} className="rounded-lg border border-line px-3 py-2 text-left hover:bg-surface-2">
                  <span className="block text-[13px] font-medium text-ink">{p.full_name}</span>
                  <span className="block text-[12px] text-ink-3">{ROLE_LABEL[p.role]}</span>
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
