import { useState } from 'react'
import * as api from '../api.js'

// Suggested rep ids for the default `jnj` loader (oncology / immunology).
const SUGGESTED = ['os_001', 'is_001']

export default function Setup({ health, busy, onStart }) {
  const [repId, setRepId] = useState(SUGGESTED[0])
  const [hcps, setHcps] = useState(null)
  const [hcpId, setHcpId] = useState('')
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState(null)

  async function loadHcps() {
    setErr(null); setLoading(true)
    try {
      const res = await api.listHcps(repId.trim())
      setHcps(res.hcps || [])
      setHcpId('')
    } catch (e) {
      setErr(e.message); setHcps(null)
    } finally {
      setLoading(false)
    }
  }

  function start() {
    const chosen = hcps?.find((h) => h.id === hcpId)
    onStart(repId.trim(), hcpId || null, chosen ? chosen.name || chosen.id : '')
  }

  return (
    <div className="setup">
      <div className="setup-card">
        <div className="setup-kicker">START A SESSION</div>
        <h1>Debrief a just-finished HCP visit</h1>
        <p className="muted">
          The rep talks; the assistant logs products, samples, access barriers, objections,
          commitments and adverse events — surfacing account context in the moment. Pick a rep
          and HCP to open a live, streaming debrief.
        </p>

        <label className="field">
          <span>Rep</span>
          <div className="row">
            <input
              value={repId}
              onChange={(e) => setRepId(e.target.value)}
              placeholder="os_001"
              onKeyDown={(e) => e.key === 'Enter' && loadHcps()}
            />
            <button className="btn" disabled={loading || !repId.trim()} onClick={loadHcps}>
              {loading ? 'Loading…' : 'Load HCPs'}
            </button>
          </div>
          <div className="suggest">
            {SUGGESTED.map((r) => (
              <button key={r} className={`chip ${repId === r ? 'on' : ''}`}
                      onClick={() => setRepId(r)}>{r}</button>
            ))}
          </div>
        </label>

        {hcps && (
          <label className="field">
            <span>HCP <em className="muted">({hcps.length} found)</em></span>
            <select value={hcpId} onChange={(e) => setHcpId(e.target.value)}>
              <option value="">Auto — richest history</option>
              {hcps.map((h) => (
                <option key={h.id} value={h.id}>
                  {h.name || h.id}{h.specialty ? ` · ${h.specialty}` : ''}
                </option>
              ))}
            </select>
          </label>
        )}

        {err && <div className="inline-err">{err}</div>}

        <button className="btn primary big" disabled={busy} onClick={start}>
          {busy ? 'Starting…' : 'Start call →'}
        </button>

        {health && health.status !== 'ok' && (
          <div className="inline-err">
            API not reachable — start it with <code>python -m callbot.apps.api</code>
          </div>
        )}
      </div>
    </div>
  )
}
