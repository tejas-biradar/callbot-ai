import { describe, it, expect } from 'vitest'
import { parseFrame, mergeTrace, upd } from './helpers.js'

describe('parseFrame', () => {
  it('parses an event + JSON data frame', () => {
    expect(parseFrame('event: token\ndata: {"text":"hi"}')).toEqual({
      type: 'token',
      data: { text: 'hi' },
    })
  })

  it('defaults the type to "message" when no event line', () => {
    expect(parseFrame('data: {"a":1}')).toEqual({ type: 'message', data: { a: 1 } })
  })

  it('falls back to raw string when data is not JSON', () => {
    expect(parseFrame('event: done\ndata: not-json')).toEqual({
      type: 'done',
      data: 'not-json',
    })
  })

  it('joins multi-line data payloads', () => {
    expect(parseFrame('data: line1\ndata: line2').data).toBe('line1\nline2')
  })

  it('returns null for a frame with no data lines', () => {
    expect(parseFrame('event: ping')).toBeNull()
    expect(parseFrame('')).toBeNull()
  })
})

describe('mergeTrace', () => {
  it('appends new events in seq order', () => {
    const out = mergeTrace([{ seq: 1, s: 'a' }], [{ seq: 2, s: 'b' }])
    expect(out.map((e) => e.seq)).toEqual([1, 2])
  })

  it('replaces an event re-sent with the same seq (start → finish)', () => {
    const out = mergeTrace([{ seq: 1, state: 'start' }], [{ seq: 1, state: 'finish' }])
    expect(out).toEqual([{ seq: 1, state: 'finish' }])
  })

  it('sorts merged events by seq regardless of arrival order', () => {
    const out = mergeTrace([{ seq: 3 }], [{ seq: 1 }, { seq: 2 }])
    expect(out.map((e) => e.seq)).toEqual([1, 2, 3])
  })

  it('returns the previous list unchanged when nothing incoming', () => {
    const prev = [{ seq: 1 }]
    expect(mergeTrace(prev, [])).toBe(prev)
    expect(mergeTrace(prev, undefined)).toBe(prev)
  })
})

describe('upd', () => {
  it('immutably updates the targeted index', () => {
    const arr = [{ n: 1 }, { n: 2 }]
    const out = upd(arr, 1, (x) => ({ ...x, n: 99 }))
    expect(out).toEqual([{ n: 1 }, { n: 99 }])
    expect(out).not.toBe(arr)
    expect(arr[1].n).toBe(2) // original untouched
  })

  it('is a no-op for an absent index', () => {
    const arr = [{ n: 1 }]
    expect(upd(arr, 5, (x) => ({ ...x, n: 0 }))).toEqual([{ n: 1 }])
  })
})
