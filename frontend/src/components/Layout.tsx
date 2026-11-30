import { useQuery } from '@tanstack/react-query'
import {
  Activity, BrainCircuit, ChevronDown, ClipboardCheck, FileText, GitCompareArrows, LayoutDashboard, LogOut, Mail, Menu, Moon,
  ScrollText, Settings, Sun, UploadCloud, Wallet, X,
} from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { NavLink, Outlet } from 'react-router-dom'
import { api } from '../lib/api'
import { inr } from '../lib/format'
import { ROLE_LABEL, useSession } from '../lib/session'
import type { LlmStatus, Metrics } from '../lib/types'
import { cx } from './ui'

interface NavItem { to: string; label: string; icon: typeof LayoutDashboard; count?: (m: Metrics) => number; tone?: 'warn' | 'hold' }
const NAV: { group: string; items: NavItem[] }[] = [
  { group: 'Overview', items: [{ to: '/', label: 'Dashboard', icon: LayoutDashboard }] },
  { group: 'Processing', items: [
    { to: '/process', label: 'Upload & process', icon: UploadCloud },
    { to: '/runs', label: 'Run history', icon: Activity },
  ] },
  { group: 'Accounts payable', items: [
    { to: '/invoices', label: 'Invoice queue', icon: FileText },
    { to: '/reconciliation', label: 'PO / GRN matching', icon: GitCompareArrows },
    { to: '/reviews', label: 'Review center', icon: ClipboardCheck, count: (m) => m.review_backlog, tone: 'warn' },
    { to: '/payments', label: 'Payment queue', icon: Wallet, count: (m) => m.payment_holds, tone: 'hold' },
    { to: '/communications', label: 'Vendor emails', icon: Mail, count: (m) => m.drafts_awaiting_approval },
  ] },
  { group: 'Governance', items: [
    { to: '/memory', label: 'Exception memory', icon: BrainCircuit },
    { to: '/audit', label: 'Audit & reports', icon: ScrollText },
    { to: '/settings', label: 'Settings', icon: Settings },
  ] },
]

function useTheme(): [boolean, () => void] {
  const [dark, setDark] = useState(() => document.documentElement.classList.contains('dark'))
  return [dark, () => {
    const next = !dark
    document.documentElement.classList.toggle('dark', next)
    try { localStorage.setItem('apn.theme', next ? 'dark' : 'light') } catch { /* ignore */ }
    setDark(next)
  }]
}

export function Layout() {
  const [open, setOpen] = useState(false)
  const metrics = useQuery({ queryKey: ['metrics'], queryFn: () => api.get<Metrics>('/dashboard/metrics'), refetchInterval: 15000 })

  return (
    <div className="flex h-full">
      {/* sidebar */}
      <aside className={cx('fixed inset-y-0 left-0 z-40 flex w-[248px] flex-col border-r border-line bg-surface transition-transform lg:static lg:translate-x-0',
        open ? 'translate-x-0' : '-translate-x-full')}>
        <div className="flex h-16 items-center gap-2.5 border-b border-line px-5">
          <img src="/favicon.svg" alt="" className="size-8" />
          <div className="leading-tight">
            <p className="text-[15px] font-semibold tracking-tight text-ink">AP Nexus</p>
            <p className="text-[11.5px] text-ink-3">Invoice intelligence</p>
          </div>
          <button className="ml-auto rounded p-1 text-ink-3 lg:hidden" onClick={() => setOpen(false)} aria-label="Close menu"><X className="size-4" /></button>
        </div>
        <nav className="flex-1 overflow-y-auto px-3 py-4 scroll-thin">
          {NAV.map((g) => (
            <div key={g.group} className="mb-5">
              <p className="mb-1.5 px-2.5 text-[11px] font-semibold uppercase tracking-wider text-ink-3">{g.group}</p>
              {g.items.map((it) => {
                const n = it.count && metrics.data ? it.count(metrics.data) : 0
                return (
                  <NavLink key={it.to} to={it.to} end={it.to === '/'} onClick={() => setOpen(false)}
                    className={({ isActive }) => cx('group mb-0.5 flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-[13.5px] font-medium transition',
                      isActive ? 'bg-accent-soft text-accent-ink' : 'text-ink-2 hover:bg-surface-3 hover:text-ink')}>
                    <it.icon className="size-[17px] shrink-0" />
                    <span className="truncate">{it.label}</span>
                    {n > 0 && (
                      <span className={cx('ml-auto rounded-full px-1.5 text-[11.5px] font-semibold num',
                        it.tone === 'hold' ? 'bg-hold-soft text-hold-ink' : it.tone === 'warn' ? 'bg-warn-soft text-warn-ink' : 'bg-surface-3 text-ink-2')}
                        title={it.tone === 'hold' ? `${n} approved invoice(s) on payment hold` : undefined}>{n}</span>
                    )}
                  </NavLink>
                )
              })}
            </div>
          ))}
        </nav>
        <div className="border-t border-line px-5 py-3 text-[11.5px] text-ink-3">
          Synthetic demo data · never pays automatically
        </div>
      </aside>
      {open && <div className="fixed inset-0 z-30 bg-black/30 lg:hidden" onClick={() => setOpen(false)} />}

      {/* main */}
      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar onMenu={() => setOpen(true)} />
        <main className="flex-1 overflow-y-auto scroll-thin">
          <div className="mx-auto w-full max-w-[1480px] px-4 py-6 sm:px-6 lg:px-8"><Outlet /></div>
        </main>
      </div>
    </div>
  )
}

function TopBar({ onMenu }: { onMenu: () => void }) {
  const [dark, toggle] = useTheme()
  const llm = useQuery({ queryKey: ['llm'], queryFn: () => api.get<LlmStatus>('/llm/status'), refetchInterval: 30000 })
  const mode = llm.data ? (llm.data.enabled ? `${llm.data.primary}${llm.data.fallbacks && llm.data.fallbacks !== 'offline' ? ` → ${llm.data.fallbacks}` : ''}` : 'offline parser') : '…'
  return (
    <header className="sticky top-0 z-20 flex h-16 shrink-0 items-center gap-3 border-b border-line bg-surface/95 px-4 backdrop-blur sm:px-6">
      <button className="rounded-md p-1.5 text-ink-2 hover:bg-surface-3 lg:hidden" onClick={onMenu} aria-label="Open menu"><Menu className="size-5" /></button>
      <div className="hidden items-center gap-2 text-[12.5px] text-ink-3 md:flex" title="Field extraction engine (LLM interprets, code decides)">
        <span className={cx('size-2 rounded-full', llm.data?.enabled ? 'bg-good' : 'bg-ink-3')} />
        Extraction: <span className="font-medium text-ink-2">{mode}</span>
      </div>
      <div className="ml-auto flex items-center gap-2">
        <button onClick={toggle} className="rounded-lg p-2 text-ink-2 hover:bg-surface-3" aria-label={dark ? 'Switch to light theme' : 'Switch to dark theme'}>
          {dark ? <Sun className="size-[18px]" /> : <Moon className="size-[18px]" />}
        </button>
        <PersonaMenu />
      </div>
    </header>
  )
}

function PersonaMenu() {
  const { user, personas, signIn, signOut } = useSession()
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const h = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false) }
    document.addEventListener('mousedown', h)
    return () => document.removeEventListener('mousedown', h)
  }, [])
  if (!user) return null
  const initials = user.full_name.split(/\s+/).map((w) => w[0]).slice(0, 2).join('').toUpperCase()
  return (
    <div className="relative" ref={ref}>
      <button onClick={() => setOpen(!open)} className="flex items-center gap-2.5 rounded-lg py-1 pl-1 pr-2 hover:bg-surface-3" aria-haspopup="menu" aria-expanded={open}>
        <span className="flex size-8 items-center justify-center rounded-full bg-accent text-[12px] font-semibold text-white">{initials}</span>
        <span className="hidden text-left leading-tight sm:block">
          <span className="block text-[13px] font-medium text-ink">{user.full_name}</span>
          <span className="block text-[11.5px] text-ink-3">{ROLE_LABEL[user.role]}{user.approval_limit ? ` · limit ${inr(user.approval_limit, true)}` : ''}</span>
        </span>
        <ChevronDown className="size-4 text-ink-3" />
      </button>
      {open && (
        <div role="menu" className="animate-enter absolute right-0 mt-2 w-[310px] rounded-xl border border-line bg-surface p-1.5 shadow-xl">
          {personas.length > 0 ? (
            <>
              <p className="px-2.5 pb-1.5 pt-1 text-[11.5px] text-ink-3">Act as (development personas — the server enforces each role)</p>
              {personas.map((p) => (
                <MenuItem key={p.username} active={p.username === user.username} onClick={() => { signIn(p.token); setOpen(false) }}>
                  <span className="block text-[13px] font-medium text-ink">{p.full_name}</span>
                  <span className="block text-[11.5px] text-ink-3">{ROLE_LABEL[p.role]}{p.approval_limit ? ` · approves up to ${inr(p.approval_limit, true)}` : ''}</span>
                </MenuItem>
              ))}
            </>
          ) : (
            <p className="px-2.5 py-2 text-[12.5px] text-ink-3">Signed in as {user.username}</p>
          )}
          <div className="my-1 border-t border-line" />
          <MenuItem onClick={() => { signOut(); setOpen(false) }}><span className="flex items-center gap-2 text-[13px] text-ink-2"><LogOut className="size-4" />Sign out</span></MenuItem>
        </div>
      )}
    </div>
  )
}

function MenuItem({ children, onClick, active }: { children: ReactNode; onClick: () => void; active?: boolean }) {
  return (
    <button role="menuitem" onClick={onClick} className={cx('block w-full rounded-lg px-2.5 py-2 text-left hover:bg-surface-3', active && 'bg-accent-soft')}>{children}</button>
  )
}
