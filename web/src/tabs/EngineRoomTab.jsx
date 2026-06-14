import { useMemo } from 'react'
import { laneColorVar } from '../theme.js'

// timeline rows (role → lane/band). Agenda (large/oneshot) is shown separately.
const ROWS = [
  { role: 'classifier', label: 'Classifier · comprehension', model: 'nano', band: 'fast' },
  { role: 'small', label: 'Phrasing · reply', model: 'mini', band: 'fast' },
  { role: 'incall', label: '§4a in-call reasoner', model: 'mini', band: 'background' },
  { role: 'extract', label: 'Rolling extractor', model: 'mini', band: 'background' },
]

export default function EngineRoomTab({ trace, stats }) {
  const llm = useMemo(
    () => (trace || []).filter((e) => e.kind === 'llm' && e.dur_ms != null),
    [trace],
  )
  const timeline = useMemo(() => llm.filter((e) => e.lane !== 'oneshot'), [llm])
  const oneshots = useMemo(() => llm.filter((e) => e.lane === 'oneshot'), [llm])

  const bg = llm.filter((e) => e.lane === 'background')
  const fast = llm.filter((e) => e.lane === 'fast')
  const bgMs = Math.round(bg.reduce((a, e) => a + (e.dur_ms || 0), 0))
  const byRole = useMemo(() => {
    const m = {}
    for (const e of llm) m[e.role] = (m[e.role] || 0) + 1
    return m
  }, [llm])

  // time window for the timeline
  const t0 = timeline.length ? Math.min(...timeline.map((e) => e.t_start_ms)) : 0
  const tEnd = timeline.length ? Math.max(...timeline.map((e) => e.t_start_ms + e.dur_ms)) : 1
  const span = Math.max(1, tEnd - t0)

  return (
    <div className="engine-tab">
      <div className="metrics">
        <MetricCard
          big={stats?.p50 != null ? `${stats.p50}ms` : '—'}
          label="on-path · first token (p50)"
          sub="classifier → phrasing, the only LLMs on the latency path"
          tone="fast"
        />
        <MetricCard
          big={stats?.full_p50 != null ? `${stats.full_p50}ms` : '—'}
          label="on-path · full reply (p50)"
          sub="streamed sentence-by-sentence to the client"
          tone="fast"
        />
        <MetricCard
          big={`${bg.length}`}
          label="background calls hidden"
          sub={`${bgMs.toLocaleString()}ms of §4a + extraction — off the latency path`}
          tone="background"
        />
        <MetricCard
          big={`${fast.length}`}
          label="on-path calls"
          sub={`across ${stats?.p50 != null ? 'this call' : '—'}`}
          tone="fast"
        />
      </div>

      <div className="timeline-wrap">
        <div className="timeline-head">
          <h3>Two-speed timeline</h3>
          <div className="tl-legend">
            <Lane name="fast" label="Fast path — ON latency" />
            <Lane name="background" label="Background — OFF latency" />
            <Lane name="oneshot" label="One-time slow path" />
          </div>
        </div>

        {timeline.length === 0 ? (
          <div className="tab-empty sm">Take a turn to see the lanes fire.</div>
        ) : (
          <div className="timeline">
            <div className="tl-band-label fast">FAST PATH · on the critical path</div>
            {ROWS.filter((r) => r.band === 'fast').map((r) => (
              <Row key={r.role} row={r} events={timeline.filter((e) => e.role === r.role)}
                   t0={t0} span={span} />
            ))}
            <div className="tl-band-label background">BACKGROUND LANES · hidden in the inter-turn gap</div>
            {ROWS.filter((r) => r.band === 'background').map((r) => (
              <Row key={r.role} row={r} events={timeline.filter((e) => e.role === r.role)}
                   t0={t0} span={span} />
            ))}
            <div className="tl-axis">
              <span>0s</span><span>{(span / 1000).toFixed(1)}s</span>
            </div>
          </div>
        )}
      </div>

      {oneshots.length > 0 && (
        <div className="oneshot-wrap">
          <h3>One-time slow path <span className="muted">· cached, off the hot path</span></h3>
          {oneshots.map((e) => (
            <div key={e.seq} className="oneshot-row" style={{ borderColor: laneColorVar('oneshot') }}>
              <span className="os-role">{e.role === 'large' ? 'Agenda generation' : e.role}</span>
              <span className="os-model mono">{e.model}</span>
              <span className="os-ms">{(e.dur_ms / 1000).toFixed(1)}s</span>
              <span className="os-note muted">{e.out_preview}</span>
            </div>
          ))}
        </div>
      )}

      <div className="role-counts">
        {Object.entries(byRole).map(([role, n]) => (
          <span key={role} className="rc-pill">{role} <b>×{n}</b></span>
        ))}
      </div>
    </div>
  )
}

function Row({ row, events, t0, span }) {
  return (
    <div className="tl-row">
      <div className="tl-row-label">
        <span className="tl-row-name">{row.label}</span>
        <span className="tl-row-model mono">{row.model}</span>
      </div>
      <div className="tl-track">
        {events.map((e) => {
          const left = ((e.t_start_ms - t0) / span) * 100
          const width = Math.max(0.6, (e.dur_ms / span) * 100)
          const ttftPct = e.ttft_ms ? (e.ttft_ms / e.dur_ms) * 100 : null
          return (
            <div
              key={e.seq}
              className="tl-bar"
              style={{ left: `${left}%`, width: `${width}%`, background: laneColorVar(e.lane) }}
              title={`${e.role} · ${e.model}\n${Math.round(e.dur_ms)}ms${e.ttft_ms ? ` (ttft ${Math.round(e.ttft_ms)}ms)` : ''}\nin: ${e.in_preview}\nout: ${e.out_preview}`}
            >
              <span className="tl-bar-ms">{Math.round(e.dur_ms)}</span>
              {ttftPct != null && <span className="tl-ttft" style={{ left: `${ttftPct}%` }} />}
            </div>
          )
        })}
      </div>
    </div>
  )
}

function MetricCard({ big, label, sub, tone }) {
  return (
    <div className={`metric-card ${tone}`}>
      <div className="mc-big">{big}</div>
      <div className="mc-label">{label}</div>
      <div className="mc-sub">{sub}</div>
    </div>
  )
}

function Lane({ name, label }) {
  return (
    <span className="tl-legend-item">
      <span className="tl-legend-dot" style={{ background: laneColorVar(name) }} />{label}
    </span>
  )
}
