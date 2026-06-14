// ─────────────────────────────────────────────────────────────────────────────
// BRANDING SKIN — the single source of truth for org/product personalization.
//
// Re-skin the entire app from here: brand identity (name, org, logo), the shared
// brand/semantic palette, and per-mode surface palettes (dark / light). Components
// never hard-code colors — they read CSS custom properties that `applyTheme(mode)`
// writes onto :root. Swap these objects (or load them from an API / env) to
// white-label the cockpit for a different brand or organization.
// ─────────────────────────────────────────────────────────────────────────────

export const brand = {
  name: 'Callbot',
  tagline: 'Field Call-Logging Assistant',
  org: 'Innovative Medicine',
  // logoUrl: set to an image/svg URL to show a real logo; null → monogram from `name`.
  logoUrl: null,
  monogram: 'CB',
}

// Tokens shared across modes — brand accents, semantic status, lanes, node colors, shape.
const base = {
  '--brand-primary': '#e8482b', // buttons, active states, highlights
  '--brand-secondary': '#5b6cff', // links, secondary highlights
  '--brand-accent': '#22d3ee', // sparkles, active graph ring

  '--ok': '#10b981',
  '--warn': '#d97706',
  '--danger': '#ef4444',
  '--info': '#3b82f6',

  // two-speed lane colors (Engine Room + Wire + tags)
  '--lane-fast': '#10b981', // on the latency critical path
  '--lane-background': '#8b5cf6', // off-path background lanes
  '--lane-oneshot': '#f59e0b', // one-time slow path (agenda gen / writeback)
  '--lane-event': '#3b82f6', // semantic events

  // graph node-kind colors
  '--node-rep': '#e8482b',
  '--node-hcp': '#06b6d4',
  '--node-account': '#5b6cff',
  '--node-barrier': '#ef4444',
  '--node-insight': '#10b981',
  '--node-product': '#f59e0b',
  '--node-interaction': '#94a3b8',
  '--node-commitment': '#8b5cf6',
  '--node-objection': '#fb923c',

  '--radius': '12px',
  '--radius-sm': '8px',
  '--font-sans': "'Inter', system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif",
  '--font-mono': "'JetBrains Mono', ui-monospace, 'SF Mono', 'Cascadia Code', Menlo, monospace",
}

// Surface + text layers per mode (the part that flips between dark and light).
const surfaces = {
  dark: {
    '--bg-0': '#0a0c12',
    '--bg-1': '#11141d',
    '--bg-2': '#171b27',
    '--bg-3': '#1f2533',
    '--border': '#262c3b',
    '--border-strong': '#39435a',
    '--text-0': '#eef1f7',
    '--text-1': '#aab3c5',
    '--text-2': '#6b7488',
    '--shadow': '0 8px 30px rgba(0,0,0,0.35)',
    '--glow-1': 'rgba(91,108,255,0.10)',
    '--glow-2': 'rgba(232,72,43,0.08)',
  },
  light: {
    '--bg-0': '#f4f6fb',
    '--bg-1': '#ffffff',
    '--bg-2': '#f3f5fa',
    '--bg-3': '#e8ecf5',
    '--border': '#dfe4ee',
    '--border-strong': '#c5cdde',
    '--text-0': '#141925',
    '--text-1': '#4b5566',
    '--text-2': '#8a93a6',
    '--shadow': '0 10px 30px rgba(20,30,60,0.12)',
    '--glow-1': 'rgba(91,108,255,0.10)',
    '--glow-2': 'rgba(232,72,43,0.07)',
  },
}

export const THEME_MODES = ['dark', 'light']

export const theme = { brand, base, surfaces }

// CSS-var helpers for JSX styling (resolve lazily in the browser).
export const nodeColorVar = (kind) => `var(--node-${kind}, var(--node-interaction))`
export const laneColorVar = (lane) => `var(--lane-${lane}, var(--lane-event))`

// Resolved (computed) color values — needed for <canvas> drawing where CSS vars
// don't apply (e.g. the force graph). Reads the live :root tokens, so switching
// theme mode also re-skins the canvas.
export function cssVar(name) {
  if (typeof document === 'undefined') return ''
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim()
}
export const nodeColor = (kind) => cssVar(`--node-${kind}`) || cssVar('--node-interaction') || '#94a3b8'
export const laneColor = (lane) => cssVar(`--lane-${lane}`) || cssVar('--lane-event') || '#3b82f6'

export function applyTheme(mode = 'dark') {
  const m = THEME_MODES.includes(mode) ? mode : 'dark'
  const root = document.documentElement
  const tokens = { ...base, ...surfaces[m] }
  for (const [k, v] of Object.entries(tokens)) root.style.setProperty(k, v)
  root.dataset.theme = m
  document.title = `${brand.name} · ${brand.tagline}`
  return m
}
