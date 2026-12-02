/* Thin API client. Every request carries the signed-in persona's X-User-Token; the backend is the
   only authority on permissions — the UI merely hides actions a role cannot perform. */

const TOKEN_KEY = 'apn.token'

export function getToken(): string | null {
  try { return sessionStorage.getItem(TOKEN_KEY) } catch { return null }
}
export function setToken(token: string | null) {
  try {
    if (token) sessionStorage.setItem(TOKEN_KEY, token)
    else sessionStorage.removeItem(TOKEN_KEY)
  } catch { /* storage unavailable */ }
}

export class ApiError extends Error {
  status: number
  detail: unknown
  constructor(status: number, message: string, detail?: unknown) {
    super(message)
    this.status = status
    this.detail = detail
  }
  get isConflict() { return this.status === 409 }
  get isForbidden() { return this.status === 403 }
}

function headers(extra?: HeadersInit): Headers {
  const h = new Headers(extra)
  const t = getToken()
  if (t) h.set('X-User-Token', t)
  return h
}

function messageOf(body: unknown, fallback: string): string {
  if (body && typeof body === 'object' && 'detail' in body) {
    const d = (body as { detail: unknown }).detail
    if (typeof d === 'string') return d
    if (Array.isArray(d)) return d.map((x) => (x && typeof x === 'object' && 'msg' in x ? String((x as { msg: unknown }).msg) : String(x))).join('; ')
  }
  return fallback
}

/** A demo deployment's access-password gate answered (session expired): reload so the server shows its sign-in page. */
function isGate(body: unknown): boolean {
  return !!body && typeof body === 'object' && (body as { gate?: unknown }).gate === true
}
function gateExpired() {
  if (typeof window !== 'undefined') window.location.assign('/')
}

export async function request<T>(
  method: string, path: string, body?: unknown, init?: RequestInit, options: { preserveForm422?: boolean } = {},
): Promise<T> {
  const isForm = body instanceof FormData
  const res = await fetch(`/api${path}`, {
    method,
    headers: headers(isForm || body === undefined ? undefined : { 'Content-Type': 'application/json' }),
    body: body === undefined ? undefined : isForm ? body : JSON.stringify(body),
    ...init,
  })
  const text = await res.text()
  let data: unknown = undefined
  if (text) {
    try { data = JSON.parse(text) } catch { data = text }
  }
  if (res.status === 401 && isGate(data)) gateExpired()
  if (!res.ok && !(res.status === 422 && isForm && options.preserveForm422 !== false)) {
    throw new ApiError(res.status, messageOf(data, `${res.status} ${res.statusText}`), data)
  }
  return data as T
}

export const api = {
  get: <T>(path: string) => request<T>('GET', path),
  post: <T>(path: string, body?: unknown) => request<T>('POST', path, body ?? {}),
  put: <T>(path: string, body?: unknown) => request<T>('PUT', path, body),
  patch: <T>(path: string, body?: unknown) => request<T>('PATCH', path, body),
  upload: <T>(path: string, form: FormData) => request<T>('POST', path, form),
  uploadStrict: <T>(path: string, form: FormData) => request<T>('POST', path, form, undefined, { preserveForm422: false }),
}

/** Fetch a protected file (document preview) as an object URL — <iframe>/<img> cannot send the token header. */
export async function fetchObjectUrl(path: string): Promise<{ url: string; type: string }> {
  const res = await fetch(`/api${path}`, { headers: headers() })
  if (!res.ok) {
    let body: unknown
    try { body = await res.json() } catch { body = undefined }
    if (res.status === 401 && isGate(body)) gateExpired()
    throw new ApiError(res.status, messageOf(body, `${res.status} ${res.statusText}`), body)
  }
  const blob = await res.blob()
  return { url: URL.createObjectURL(blob), type: blob.type }
}

/** Server-Sent Events over fetch (so the auth header is sent). Calls onEvent per event; resolves when the stream ends. */
export async function streamEvents(
  path: string,
  onEvent: (event: string, data: unknown) => void,
  signal: AbortSignal,
  onActivity?: () => void,
): Promise<void> {
  const res = await fetch(`/api${path}`, { headers: headers({ Accept: 'text/event-stream' }), signal })
  if (!res.ok || !res.body) throw new ApiError(res.status, `Live stream unavailable (${res.status})`)
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    onActivity?.()
    buf += decoder.decode(value, { stream: true })
    let idx: number
    while ((idx = buf.indexOf('\n\n')) >= 0) {
      const chunk = buf.slice(0, idx)
      buf = buf.slice(idx + 2)
      let event = 'message'
      const dataLines: string[] = []
      for (const line of chunk.split('\n')) {
        if (line.startsWith('event:')) event = line.slice(6).trim()
        else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart())
      }
      if (!dataLines.length && event === 'message') continue // comment / heartbeat only
      let data: unknown = dataLines.join('\n')
      try { data = JSON.parse(data as string) } catch { /* keep raw */ }
      onEvent(event, data)
    }
  }
}
