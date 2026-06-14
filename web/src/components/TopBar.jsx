export default function TopBar({
  brand, health, live, session, hcpName, stats, aeCount,
  tabs, tab, onTab, ending, onEnd, mode, onToggleTheme,
}) {
  const ok = health?.status === 'ok'
  return (
    <header className="topbar">
      <div className="tb-brand">
        <Logo brand={brand} />
        <div className="tb-brand-text">
          <div className="tb-name">{brand.name}</div>
          <div className="tb-org">{brand.org} · {brand.tagline}</div>
        </div>
      </div>

      {live && (
        <nav className="tb-tabs" role="tablist">
          {tabs.map((t) => (
            <button
              key={t.id}
              role="tab"
              aria-selected={tab === t.id}
              className={`tb-tab ${tab === t.id ? 'active' : ''}`}
              title={t.hint}
              onClick={() => onTab(t.id)}
            >
              {t.label}
            </button>
          ))}
        </nav>
      )}

      <div className="tb-right">
        <button
          className="theme-toggle"
          onClick={onToggleTheme}
          title={`Switch to ${mode === 'dark' ? 'light' : 'dark'} theme`}
          aria-label="Toggle theme"
        >
          {mode === 'dark' ? '☀' : '☾'}
        </button>
        {live ? (
          <>
            <div className="tb-meta">
              <span className="tb-hcp">{hcpName}</span>
              <span className="tb-sid">#{session?.session_id?.slice(0, 8)}</span>
            </div>
            <Metric label="on-path p50" value={stats.p50 != null ? `${stats.p50}ms` : '—'} />
            {aeCount > 0 && <span className="pill danger">AE ×{aeCount}</span>}
            <button className="btn end" disabled={ending} onClick={onEnd}>
              {ending ? 'Writing back…' : 'End call'}
            </button>
          </>
        ) : (
          <div className="tb-health">
            <span className={`pill ${ok ? 'ok' : 'bad'}`}>{ok ? 'API online' : `API ${health?.status || '…'}`}</span>
            {ok && <span className="muted mono">{health.models?.phrasing}</span>}
          </div>
        )}
      </div>
    </header>
  )
}

function Logo({ brand }) {
  if (brand.logoUrl) return <img className="tb-logo-img" src={brand.logoUrl} alt={brand.name} />
  return <div className="tb-logo">{brand.monogram || brand.name?.slice(0, 2).toUpperCase()}</div>
}

function Metric({ label, value }) {
  return (
    <div className="tb-metric">
      <div className="tb-metric-val">{value}</div>
      <div className="tb-metric-lbl">{label}</div>
    </div>
  )
}
