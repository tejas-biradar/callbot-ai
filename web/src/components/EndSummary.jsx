export default function EndSummary({ summary, onClose }) {
  const it = summary.interaction || {}
  const lat = summary.latency_ms || {}
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h2>Call written back</h2>
          <span className="muted mono">#{summary.session_id?.slice(0, 8)}</span>
        </div>
        <p className="muted">
          Authoritative end-of-call extraction → store → next-visit agenda regenerated
          (the slow path, off the conversational path).
        </p>

        <div className="wb-grid">
          <Field label="Products discussed" value={list(it.products_discussed)} />
          <Field label="Samples" value={
            (it.samples || []).map((s) => `${s.product_id} ×${s.qty}`).join(', ') || '—'} />
          <Field label="Objections" value={list(it.objections)} />
          <Field label="Commitments" value={list(it.commitments)} />
          <Field label="Sentiment" value={it.sentiment || '—'} />
          <Field label="Adverse event" value={it.adverse_event_flag ? 'YES — routed to safety' : 'none'}
                 tone={it.adverse_event_flag ? 'danger' : ''} />
          <Field label="Key points" value={it.key_points || '—'} full />
        </div>

        <div className="wb-stats">
          <span>AE routed total: <b>{summary.ae_events_routed_total ?? 0}</b></span>
          <span>§4a acted on: <b>{summary.incall_4a_acted_on ?? 0}</b></span>
          <span>turns: <b>{lat.turns ?? 0}</b></span>
          <span>first-token p50: <b>{lat.first_token_p50 ?? '—'}ms</b></span>
        </div>

        <button className="btn primary big" onClick={onClose}>Start a new call</button>
      </div>
    </div>
  )
}

function Field({ label, value, full, tone }) {
  return (
    <div className={`wb-field ${full ? 'full' : ''}`}>
      <div className="wb-label">{label}</div>
      <div className={`wb-value ${tone || ''}`}>{value}</div>
    </div>
  )
}

const list = (xs) => (xs && xs.length ? xs.join(', ') : '—')
