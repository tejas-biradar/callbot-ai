import { useCallback, useEffect, useRef, useState } from 'react'
import * as api from './api.js'
import { mergeTrace, upd } from './lib/helpers.js'
import { theme, applyTheme } from './theme.js'
import TopBar from './components/TopBar.jsx'
import Setup from './components/Setup.jsx'
import EndSummary from './components/EndSummary.jsx'
import ConversationTab from './tabs/ConversationTab.jsx'
import GraphTab from './tabs/GraphTab.jsx'
import EngineRoomTab from './tabs/EngineRoomTab.jsx'
import WireTab from './tabs/WireTab.jsx'

const TABS = [
  { id: 'conversation', label: 'Conversation', hint: 'What the rep sees' },
  { id: 'graph', label: 'GraphRAG', hint: 'Hot in-memory account graph' },
  { id: 'engine', label: 'Engine Room', hint: 'Two-speed latency timeline' },
  { id: 'wire', label: 'Wire', hint: 'Live backend transactions' },
]

export default function App() {
  const [health, setHealth] = useState(null)
  const [phase, setPhase] = useState('setup')
  const [tab, setTab] = useState('conversation')
  const [mode, setMode] = useState(() => localStorage.getItem('cb-theme') || 'dark')

  const [session, setSession] = useState(null)
  const [hcpName, setHcpName] = useState('')
  const [messages, setMessages] = useState([])
  const [slots, setSlots] = useState([])
  const [stats, setStats] = useState({ agendaCovered: 0, n4a: 0, p50: null, full_p50: null })
  const [lastTurn, setLastTurn] = useState(null)
  const [aeCount, setAeCount] = useState(0)
  const [graph, setGraph] = useState(null)
  const [trace, setTrace] = useState([])
  const [busy, setBusy] = useState(false)
  const [ending, setEnding] = useState(false)
  const [summary, setSummary] = useState(null)
  const [error, setError] = useState(null)

  const sinceRef = useRef(0)
  const abortRef = useRef(null)  // cancels the in-flight streaming turn

  useEffect(() => {
    api.getHealth().then(setHealth).catch(() => setHealth({ status: 'unreachable' }))
  }, [])

  function toggleTheme() {
    const next = mode === 'dark' ? 'light' : 'dark'
    setMode(next)
    applyTheme(next)
    localStorage.setItem('cb-theme', next)
  }

  // ---- live pollers: trace feed (~600ms) while a call is active --------------
  useEffect(() => {
    if (phase !== 'live' || !session) return
    let alive = true
    const tick = async () => {
      try {
        const res = await api.getTrace(session.session_id, sinceRef.current)
        if (!alive) return
        if (res.events?.length) {
          sinceRef.current = res.last_seq
          setTrace((t) => mergeTrace(t, res.events)) // replace in-flight events by seq
        }
      } catch { /* transient */ }
    }
    tick()
    const h = setInterval(tick, 600)
    return () => { alive = false; clearInterval(h) }
  }, [phase, session])

  const refreshGraph = useCallback(async (sid) => {
    try { setGraph(await api.getGraph(sid)) } catch { /* ignore */ }
  }, [])

  async function handleStart(repId, hcpId, hcpDisplayName) {
    setError(null); setBusy(true)
    try {
      const s = await api.startCall(repId, hcpId)
      sinceRef.current = 0
      setSession(s)
      setHcpName(hcpDisplayName || s.hcp_id)
      // The bot initiates the call: seed its opening greeting as the first turn so the
      // rep sees the debrief start before they speak (backend already phrased it).
      setMessages(s.greeting
        ? [{ speaker: 'bot', text: s.greeting, meta: { kind: 'GREETING' } }]
        : [])
      setSlots([]); setTrace([])
      setStats({ agendaCovered: 0, n4a: 0, p50: null, full_p50: null })
      setLastTurn(null); setAeCount(0); setSummary(null)
      setPhase('live'); setTab('conversation')
      refreshGraph(s.session_id)
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  async function handleSend(text) {
    if (!session || busy) return
    const utt = text.trim()
    if (!utt) return
    setError(null); setBusy(true)

    const botIndex = messages.length + 1
    setMessages((m) => [
      ...m,
      { speaker: 'rep', text: utt },
      { speaker: 'bot', text: '', streaming: true, meta: null },
    ])

    // Abort any prior in-flight turn, then make this turn cancellable.
    abortRef.current?.abort()
    const ctrl = new AbortController()
    abortRef.current = ctrl

    try {
      for await (const ev of api.streamTurn(session.session_id, utt, ctrl.signal)) {
        if (ev.type === 'meta') {
          setMessages((m) => upd(m, botIndex, (b) => ({ ...b, meta: ev.data })))
        } else if (ev.type === 'token') {
          const piece = ev.data?.text ?? ''
          setMessages((m) => upd(m, botIndex, (b) => ({ ...b, text: b.text + piece })))
        } else if (ev.type === 'done') {
          const d = ev.data
          setMessages((m) => upd(m, botIndex, (b) => ({
            ...b, text: d.reply || b.text, streaming: false,
            meta: { kind: d.kind, via_4a: d.via_4a, ae_routed: d.ae_routed },
          })))
          setSlots(d.slots_filled || [])
          setLastTurn({
            kind: d.kind, via_4a: d.via_4a, ae_routed: d.ae_routed,
            first_token_ms: d.first_token_ms, full_ms: d.full_ms,
          })
          if (d.ae_routed) setAeCount((n) => n + 1)
        }
      }
      const call = await api.getCall(session.session_id)
      setStats({
        agendaCovered: call.agenda_covered ?? 0,
        n4a: call.incall_4a_acted_on ?? 0,
        p50: call.latency_ms?.first_token_p50 ?? null,
        full_p50: call.latency_ms?.full_p50 ?? null,
      })
      setSlots(call.slots_filled || [])
      refreshGraph(session.session_id)
    } catch (e) {
      if (e.name === 'AbortError') {
        // User stopped the turn — settle the bubble, no error banner.
        setMessages((m) => upd(m, botIndex, (b) => ({
          ...b, text: b.text || '■ (stopped)', streaming: false,
        })))
      } else {
        setError(e.message)
        setMessages((m) => upd(m, botIndex, (b) => ({
          ...b, text: b.text || '⚠ (turn failed)', streaming: false,
        })))
      }
    } finally {
      if (abortRef.current === ctrl) abortRef.current = null
      setBusy(false)
    }
  }

  function handleStop() {
    abortRef.current?.abort()
  }

  async function handleEnd() {
    if (!session) return
    setEnding(true); setError(null)
    try {
      setSummary(await api.endCall(session.session_id))
    } catch (e) {
      setError(e.message)
    } finally {
      setEnding(false)
    }
  }

  function handleReset() {
    abortRef.current?.abort()
    setSummary(null); setSession(null); setPhase('setup')
  }

  return (
    <div className="app">
      <TopBar
        brand={theme.brand}
        health={health}
        live={phase === 'live'}
        session={session}
        hcpName={hcpName}
        stats={stats}
        aeCount={aeCount}
        tabs={TABS}
        tab={tab}
        onTab={setTab}
        ending={ending}
        onEnd={handleEnd}
        mode={mode}
        onToggleTheme={toggleTheme}
      />

      {error && (
        <div className="error-banner" onClick={() => setError(null)}>
          {error} <span className="dismiss">— dismiss</span>
        </div>
      )}

      {phase === 'setup' ? (
        <Setup health={health} busy={busy} onStart={handleStart} />
      ) : (
        <main className="stage">
          {tab === 'conversation' && (
            <ConversationTab
              session={session} hcpName={hcpName} messages={messages}
              slots={slots} stats={stats} lastTurn={lastTurn} aeCount={aeCount}
              busy={busy} onSend={handleSend} onStop={handleStop}
            />
          )}
          {tab === 'graph' && <GraphTab graph={graph} />}
          {tab === 'engine' && <EngineRoomTab trace={trace} stats={stats} />}
          {tab === 'wire' && <WireTab trace={trace} />}
        </main>
      )}

      {summary && <EndSummary summary={summary} onClose={handleReset} />}
    </div>
  )
}

