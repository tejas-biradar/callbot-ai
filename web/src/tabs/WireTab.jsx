import { useEffect, useMemo, useRef, useState } from 'react'
import { laneColorVar } from '../theme.js'

const LANES = ['fast', 'background', 'oneshot', 'event']
const LANE_LABEL = { fast: 'FAST', background: 'BG', oneshot: 'ONCE', event: 'EVT' }

export default function WireTab({ trace }) {
  const [on, setOn] = useState(() => new Set(LANES))
  const [autoscroll, setAutoscroll] = useState(true)
  const endRef = useRef(null)

  const t0 = trace.length ? trace[0].t_start_ms : 0
  const rows = useMemo(
    () => (trace || []).filter((e) => on.has(e.lane)),
    [trace, on],
  )

  useEffect(() => {
    if (autoscroll) endRef.current?.scrollIntoView({ block: 'end' })
  }, [rows, autoscroll])

  const toggle = (lane) => {
    setOn((s) => {
      const n = new Set(s)
      n.has(lane) ? n.delete(lane) : n.add(lane)
      return n
    })
  }

  return (
    <div className="wire-tab">
      <div className="wire-bar">
        <div className="wire-filters">
          {LANES.map((l) => (
            <button
              key={l}
              className={`chip lane-chip ${on.has(l) ? 'on' : ''}`}
              style={{ '--c': laneColorVar(l) }}
              onClick={() => toggle(l)}
            >
              {LANE_LABEL[l]}
            </button>
          ))}
        </div>
        <label className="wire-auto">
          <input type="checkbox" checked={autoscroll}
                 onChange={(e) => setAutoscroll(e.target.checked)} />
          auto-scroll
        </label>
        <span className="muted mono">{rows.length} events</span>
      </div>

      <div className="wire-feed">
        {rows.length === 0 ? (
          <div className="tab-empty sm">Backend transactions stream here as the call runs.</div>
        ) : (
          rows.map((e) => <WireRow key={e.seq} e={e} t0={t0} />)
        )}
        <div ref={endRef} />
      </div>
    </div>
  )
}

function WireRow({ e, t0 }) {
  const rel = ((e.t_start_ms - t0) / 1000).toFixed(2)
  const ms = e.dur_ms != null ? `${Math.round(e.dur_ms)}ms` : (e.status === 'start' ? '…' : '')
  const ttft = e.ttft_ms != null ? ` ttft ${Math.round(e.ttft_ms)}` : ''
  return (
    <div className={`wire-row ${e.status === 'error' ? 'err' : ''}`}>
      <span className="wr-t mono">+{rel}s</span>
      <span className="wr-lane" style={{ background: laneColorVar(e.lane) }}>
        {LANE_LABEL[e.lane] || e.lane}
      </span>
      <span className="wr-role mono">{e.role || e.kind}{e.model ? `·${e.model}` : ''}</span>
      <span className="wr-label">{e.label}</span>
      {e.in_preview && <span className="wr-io in">{e.in_preview}</span>}
      {e.out_preview && <span className="wr-io out">→ {e.out_preview}</span>}
      <span className="wr-ms mono">{ms}{ttft}</span>
    </div>
  )
}
