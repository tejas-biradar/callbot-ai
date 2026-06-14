const SLOT_LABELS = {
  products_discussed: 'Products',
  samples: 'Samples',
  key_points: 'Key points',
  objections: 'Objections',
  commitments_next_steps: 'Commitments',
  adverse_event_flag: 'Adverse event',
  sentiment: 'Sentiment',
}
const SLOT_ORDER = Object.keys(SLOT_LABELS)

export default function ContextPanel({ session, slots, stats, lastTurn }) {
  const filled = new Set(slots || [])
  const barriers = session?.account_barriers || []
  const insights = session?.account_insights || []
  const agenda = session?.agenda || []
  const covered = stats?.agendaCovered ?? 0

  return (
    <aside className="ctx">
      <Section title="Account context" tag="GraphRAG">
        {barriers.length === 0 && insights.length === 0 && (
          <div className="ctx-empty">No barriers or insights on file.</div>
        )}
        {barriers.map((b, i) => (
          <div key={`b${i}`} className="ctx-item barrier"><span className="ic">⚠</span>{b}</div>
        ))}
        {insights.map((s, i) => (
          <div key={`i${i}`} className="ctx-item insight"><span className="ic">✦</span>{s}</div>
        ))}
      </Section>

      <Section title="Agenda" tag={`${covered}/${agenda.length} covered`}>
        {agenda.length === 0 && <div className="ctx-empty">No agenda.</div>}
        {agenda.map((q, i) => (
          <div key={i} className={`ctx-agenda ${i < covered ? 'done' : ''}`}>
            <span className="ic">{i < covered ? '✓' : '○'}</span>{q}
          </div>
        ))}
      </Section>

      <Section title="Slots captured" tag={`${filled.size}/${SLOT_ORDER.length}`}>
        <div className="slots-grid">
          {SLOT_ORDER.map((k) => (
            <div key={k} className={`slot ${filled.has(k) ? 'on' : ''}`}>
              <span className="dot" />{SLOT_LABELS[k]}
            </div>
          ))}
        </div>
      </Section>

      <Section title="Last turn">
        {!lastTurn ? (
          <div className="ctx-empty">Awaiting first turn…</div>
        ) : (
          <div className="lastturn">
            <Stat label="action" value={lastTurn.kind} />
            <Stat label="first token" value={fmt(lastTurn.first_token_ms)} />
            <Stat label="full reply" value={fmt(lastTurn.full_ms)} />
            <div className="lastturn-flags">
              {lastTurn.via_4a && <span className="pill lane bg">via §4a</span>}
              {lastTurn.ae_routed && <span className="pill danger">AE routed</span>}
            </div>
          </div>
        )}
      </Section>
    </aside>
  )
}

function Section({ title, tag, children }) {
  return (
    <section className="ctx-section">
      <div className="ctx-head">
        <h3>{title}</h3>
        {tag && <span className="ctx-tag">{tag}</span>}
      </div>
      {children}
    </section>
  )
}

function Stat({ label, value }) {
  return (
    <div className="stat">
      <span className="stat-val">{value}</span>
      <span className="stat-lbl">{label}</span>
    </div>
  )
}

const fmt = (ms) => (ms == null ? '—' : `${Math.round(ms)}ms`)
