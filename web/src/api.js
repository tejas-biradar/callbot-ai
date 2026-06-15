// Thin client over the callbot FastAPI surface.
//
// API base URL is configurable for multi-origin deployments (SPA served apart from
// the API): set VITE_API_BASE at build time (e.g. "https://api.example.com"). When
// unset it is "" → same-origin, which in dev resolves through the Vite proxy (→ :8000).
import { parseFrame } from './lib/helpers.js'

const BASE = (import.meta.env?.VITE_API_BASE ?? '').replace(/\/$/, '')
const url = (path) => `${BASE}${path}`

async function jsonOrThrow(res, what) {
  if (!res.ok) {
    let detail = ''
    try {
      detail = (await res.json())?.detail ?? ''
    } catch {
      /* ignore */
    }
    throw new Error(`${what} failed (${res.status})${detail ? ': ' + detail : ''}`)
  }
  return res.json()
}

export function getHealth() {
  return fetch(url('/health')).then((r) => jsonOrThrow(r, 'health'))
}

export function listHcps(repId) {
  return fetch(url(`/reps/${encodeURIComponent(repId)}/hcps`)).then((r) =>
    jsonOrThrow(r, 'hcp lookup'),
  )
}

export function startCall(repId, hcpId) {
  const body = { rep_id: repId }
  if (hcpId) body.hcp_id = hcpId
  return fetch(url('/calls'), {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  }).then((r) => jsonOrThrow(r, 'start call'))
}

export function getCall(sid) {
  return fetch(url(`/calls/${sid}`)).then((r) => jsonOrThrow(r, 'get call'))
}

export function getGraph(sid) {
  return fetch(url(`/calls/${sid}/graph`)).then((r) => jsonOrThrow(r, 'graph'))
}

export function getTrace(sid, since = 0) {
  const q = new URLSearchParams({ since: String(since), session: sid })
  return fetch(url(`/trace?${q}`)).then((r) => jsonOrThrow(r, 'trace'))
}

export function endCall(sid) {
  return fetch(url(`/calls/${sid}/end`), { method: 'POST' }).then((r) => jsonOrThrow(r, 'end call'))
}

// SSE-over-POST: native EventSource can't POST, so we read the body stream and parse
// the `event:`/`data:` frames ourselves. Yields { type, data } per frame.
export async function* streamTurn(sid, utterance, signal) {
  const res = await fetch(url(`/calls/${sid}/turn/stream`), {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ utterance }),
    signal,
  })
  if (!res.ok || !res.body) throw new Error(`turn failed (${res.status})`)

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    let sep
    while ((sep = buf.indexOf('\n\n')) !== -1) {
      const frame = buf.slice(0, sep)
      buf = buf.slice(sep + 2)
      const ev = parseFrame(frame)
      if (ev) yield ev
    }
  }
}
