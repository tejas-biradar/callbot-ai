import { useState } from 'react'

const SUGGESTIONS = [
  'I left 6 samples of Darzalex and she was glad to have them.',
  'She had concerns about cost and coverage for her patients.',
  'One patient on Tremfya reported a bad rash last week.',
  'Traffic was brutal getting to the clinic today.',
]

export default function Composer({ disabled, onSend, onStop }) {
  const [text, setText] = useState('')

  function submit(e) {
    e?.preventDefault()
    const t = text.trim()
    if (!t || disabled) return
    onSend(t)
    setText('')
  }

  return (
    <div className="composer">
      <div className="composer-suggest">
        {SUGGESTIONS.map((s) => (
          <button key={s} className="chip ghost" disabled={disabled}
                  onClick={() => onSend(s)} title="send this line">
            {s.length > 42 ? s.slice(0, 40) + '…' : s}
          </button>
        ))}
      </div>
      <form className="composer-bar" onSubmit={submit}>
        <textarea
          rows={1}
          value={text}
          disabled={disabled}
          placeholder="Speak as the rep — debrief the visit…"
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) submit(e)
          }}
        />
        {disabled && onStop ? (
          <button type="button" className="btn stop" onClick={onStop} title="stop the streaming reply">
            ■ Stop
          </button>
        ) : (
          <button className="btn primary" disabled={disabled || !text.trim()} onClick={submit}>
            Send
          </button>
        )}
      </form>
    </div>
  )
}
