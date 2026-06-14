import { useEffect, useMemo, useRef, useState } from 'react'
import ForceGraph2D from 'react-force-graph-2d'
import { nodeColor, nodeColorVar, cssVar } from '../theme.js'

const KIND_ORDER = ['rep', 'hcp', 'account', 'barrier', 'insight', 'product',
  'interaction', 'commitment', 'objection']

export default function GraphTab({ graph }) {
  const wrapRef = useRef(null)
  const fgRef = useRef(null)
  const [dim, setDim] = useState({ w: 800, h: 600 })

  // size to container
  useEffect(() => {
    if (!wrapRef.current) return
    const ro = new ResizeObserver(([e]) => {
      const { width, height } = e.contentRect
      setDim({ w: Math.max(320, width), h: Math.max(320, height) })
    })
    ro.observe(wrapRef.current)
    return () => ro.disconnect()
  }, [])

  const raised = useMemo(() => new Set(graph?.raised_texts || []), [graph])
  const activeNode = graph?.active_hcp_node

  const data = useMemo(() => {
    if (!graph?.nodes) return { nodes: [], links: [] }
    const nodes = graph.nodes.map((n) => ({
      id: n.id,
      kind: n.kind,
      label: n.label || n.id,
      text: n.text,
      raised: (n.kind === 'barrier' || n.kind === 'insight') && raised.has(n.text),
      active: n.id === activeNode,
    }))
    const links = (graph.edges || []).map((e) => ({ source: e.source, target: e.target, rel: e.rel }))
    return { nodes, links }
  }, [graph, raised, activeNode])

  // keep a smooth pulse going for highlighted nodes (canvas redraw loop)
  useEffect(() => {
    let raf
    const loop = () => { fgRef.current?.refresh?.(); raf = requestAnimationFrame(loop) }
    raf = requestAnimationFrame(loop)
    return () => cancelAnimationFrame(raf)
  }, [])

  const accent = cssVar('--brand-accent') || '#22d3ee'
  const danger = cssVar('--danger') || '#f87171'

  const paintNode = (node, ctx, scale) => {
    const pulse = 0.5 + 0.5 * Math.sin(performance.now() / 350)
    const base = node.kind === 'rep' ? 7 : node.active ? 6.5 : node.raised ? 5.5 : 4
    const r = base
    // glow ring for retrieved (raised) notes + active HCP
    if (node.raised || node.active) {
      const ringColor = node.raised ? danger : accent
      ctx.beginPath()
      ctx.arc(node.x, node.y, r + 3 + pulse * 4, 0, 2 * Math.PI)
      ctx.strokeStyle = ringColor
      ctx.globalAlpha = 0.35 + 0.45 * pulse
      ctx.lineWidth = 1.6
      ctx.stroke()
      ctx.globalAlpha = 1
    }
    ctx.beginPath()
    ctx.arc(node.x, node.y, r, 0, 2 * Math.PI)
    ctx.fillStyle = nodeColor(node.kind)
    ctx.fill()
    if (node.active || node.kind === 'rep') {
      ctx.lineWidth = 1.2
      ctx.strokeStyle = cssVar('--bg-0') || '#0a0c12'
      ctx.stroke()
    }
    // label for the important / highlighted nodes (and when zoomed in)
    const showLabel = node.kind === 'rep' || node.active || node.raised || scale > 1.6
    if (showLabel) {
      const txt = node.label.length > 28 ? node.label.slice(0, 27) + '…' : node.label
      const fs = Math.max(3.5, 11 / scale)
      ctx.font = `${fs}px Inter, sans-serif`
      ctx.fillStyle = node.raised ? danger : (cssVar('--text-1') || '#cdd4e2')
      ctx.textAlign = 'center'
      ctx.fillText(txt, node.x, node.y + r + fs + 1)
    }
  }

  if (!graph) {
    return <div className="tab-empty">Loading hot graph…</div>
  }

  return (
    <div className="graph-tab">
      <div className="graph-canvas" ref={wrapRef}>
        <ForceGraph2D
          ref={fgRef}
          width={dim.w}
          height={dim.h}
          graphData={data}
          backgroundColor="rgba(0,0,0,0)"
          nodeRelSize={4}
          nodeLabel={(n) => `${n.kind}: ${n.text || n.label}`}
          nodeCanvasObject={paintNode}
          linkColor={() => 'rgba(120,132,160,0.22)'}
          linkWidth={0.7}
          linkDirectionalParticles={0}
          cooldownTicks={120}
          onNodeClick={(n) => fgRef.current?.centerAt(n.x, n.y, 600)}
        />
        <Legend />
      </div>
      <aside className="graph-side">
        <h3>Hot working set</h3>
        <p className="muted">
          In-memory GraphRAG for this rep — served warm, no DB round-trip. The bot traverses
          it to ground replies and surface account context.
        </p>
        <div className="graph-counts">
          {KIND_ORDER.map((k) => {
            const c = data.nodes.filter((n) => n.kind === k).length
            if (!c) return null
            return (
              <div key={k} className="gc-row">
                <span className="gc-dot" style={{ background: nodeColorVar(k) }} />
                <span className="gc-kind">{k}</span>
                <span className="gc-num">{c}</span>
              </div>
            )
          })}
        </div>

        <h3 className="mt">Retrieved this call</h3>
        {(graph.raised_texts || []).length === 0 ? (
          <p className="muted">Nothing surfaced yet. When the bot pulls a barrier/insight from
            the graph, its node lights up here.</p>
        ) : (
          <ul className="raised-list">
            {graph.raised_texts.map((t, i) => (
              <li key={i}><span className="ic">◉</span>{t}</li>
            ))}
          </ul>
        )}
      </aside>
    </div>
  )
}

function Legend() {
  const items = [
    ['hcp', 'HCP'], ['account', 'Account'], ['barrier', 'Barrier'],
    ['insight', 'Insight'], ['product', 'Product'], ['rep', 'Rep'],
  ]
  return (
    <div className="graph-legend">
      {items.map(([k, label]) => (
        <span key={k} className="lg-item">
          <span className="lg-dot" style={{ background: nodeColorVar(k) }} />{label}
        </span>
      ))}
    </div>
  )
}
