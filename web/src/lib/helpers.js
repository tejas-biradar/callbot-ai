// Pure, framework-free helpers — unit-tested in helpers.test.js.
// Kept out of api.js / App.jsx so they can be imported without React or fetch.

// Parse one SSE frame ("event:"/"data:" lines) into { type, data }.
// Returns null for an empty frame. JSON-decodes the data payload when possible.
export function parseFrame(frame) {
  let event = 'message'
  const dataLines = []
  for (const line of frame.split('\n')) {
    if (line.startsWith('event:')) event = line.slice(6).trim()
    else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
  }
  if (!dataLines.length) return null
  const raw = dataLines.join('\n')
  try {
    return { type: event, data: JSON.parse(raw) }
  } catch {
    return { type: event, data: raw }
  }
}

// Merge polled trace events into the existing list, replacing any event re-sent
// with an updated state (start → finish) by its `seq`, and keeping seq order.
export function mergeTrace(prev, incoming) {
  if (!incoming?.length) return prev
  const bySeq = new Map(prev.map((e) => [e.seq, e]))
  for (const e of incoming) bySeq.set(e.seq, e)
  return Array.from(bySeq.values()).sort((a, b) => a.seq - b.seq)
}

// Immutably update array index `i` via `fn`; no-op if the index is absent.
export function upd(arr, i, fn) {
  const next = arr.slice()
  if (next[i]) next[i] = fn(next[i])
  return next
}
