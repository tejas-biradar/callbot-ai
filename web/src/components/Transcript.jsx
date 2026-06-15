import { useEffect, useRef } from 'react'

const KIND_LABEL = {
  GREETING: 'greeting',
  ASK: 'ask',
  ACKNOWLEDGE: 'ack',
  ACK_CONCERN: 'concern',
  SURFACE: 'surface',
  AE_ACK: 'adverse event',
  DECLINE: 'off-domain',
  WRAP_UP: 'wrap-up',
}

export default function Transcript({ messages }) {
  const endRef = useRef(null)
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages])

  return (
    <div className="transcript">
      {messages.length === 0 && (
        <div className="empty-hint">
          The bot initiates the debrief and greets you by name to start.<br />
          Try: <em>“I left 6 samples of Darzalex and she had concerns about cost and coverage.”</em>
        </div>
      )}
      {messages.map((m, i) => (
        <Bubble key={i} m={m} />
      ))}
      <div ref={endRef} />
    </div>
  )
}

function Bubble({ m }) {
  const isRep = m.speaker === 'rep'
  const kind = m.meta?.kind
  return (
    <div className={`bubble-row ${isRep ? 'rep' : 'bot'}`}>
      <div className="who">{isRep ? 'REP' : 'BOT'}</div>
      <div className="bubble">
        <div className="bubble-text">
          {m.text}
          {m.streaming && <span className="cursor">▌</span>}
        </div>
        {!isRep && (kind || m.meta?.via_4a || m.meta?.ae_routed) && (
          <div className="bubble-tags">
            {kind && <span className={`tag kind-${kind}`}>{KIND_LABEL[kind] || kind}</span>}
            {m.meta?.via_4a && <span className="tag via4a">via §4a</span>}
            {m.meta?.ae_routed && <span className="tag ae">→ safety queue</span>}
          </div>
        )}
      </div>
    </div>
  )
}
