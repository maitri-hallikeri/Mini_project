/**
 * TopologyMap — Live SVG topology showing traffic flow and security state.
 * No new npm dependencies. Pure SVG + React hooks.
 */
import { useRef, useEffect, useState } from 'react'

// ── prefers-reduced-motion (read once at module load) ─────────────────────────
const PREFERS_REDUCED =
  typeof window !== 'undefined' &&
  window.matchMedia('(prefers-reduced-motion: reduce)').matches

// ── layout constants ──────────────────────────────────────────────────────────
const W = 700, H = 220

// Node centres (x,y) in a 700×220 viewBox
const NODES = {
  clients:    { x: 60,  y: 110, label: 'Clients',     shape: 'circle' },
  attackers:  { x: 60,  y: 190, label: 'Attackers',   shape: 'circle' },
  nginx:      { x: 280, y: 110, label: 'Nginx',        shape: 'shield' },
  app1:       { x: 500, y: 60,  label: 'app1',         shape: 'circle' },
  app2:       { x: 500, y: 160, label: 'app2',         shape: 'circle' },
  controller: { x: 280, y: 10,  label: 'Controller',   shape: 'diamond' },
}

// Links: from→to, dashed flag, dotColor, id
const LINKS = [
  { id: 'cl-ng',  from: 'clients',    to: 'nginx',      dashed: false },
  { id: 'ng-a1',  from: 'nginx',      to: 'app1',       dashed: false },
  { id: 'ng-a2',  from: 'nginx',      to: 'app2',       dashed: false },
  { id: 'ct-ng',  from: 'controller', to: 'nginx',      dashed: true  },
  { id: 'atk-ng', from: 'attackers',  to: 'nginx',      dashed: false, attack: true },
]

const NODE_R = 26  // base radius for circle nodes

// colour helpers
const LEVEL_COL = { LOW: '#22c55e', MEDIUM: '#f59e0b', HIGH: '#f97316', CRITICAL: '#ef4444' }
const STATUS_COL = { HEALTHY: '#22c55e', UNHEALTHY: '#f97316', RESTARTING: '#fbbf24', DEGRADED: '#ef4444' }
const levelCol   = l => LEVEL_COL[l]  || '#38bdf8'
const replicaCol = s => STATUS_COL[s] || '#94a3b8'

// ── dot physics ──────────────────────────────────────────────────────────────
function lerp(a, b, t) { return a + (b - a) * t }

function linkEndpoints(lid) {
  const lk = LINKS.find(l => l.id === lid)
  if (!lk) return { x1: 0, y1: 0, x2: 0, y2: 0 }
  const f = NODES[lk.from], t = NODES[lk.to]
  // shorten by NODE_R so dots start/end at node edge
  const dx = t.x - f.x, dy = t.y - f.y
  const len = Math.sqrt(dx * dx + dy * dy) || 1
  const ux = dx / len, uy = dy / len
  return {
    x1: f.x + ux * NODE_R, y1: f.y + uy * NODE_R,
    x2: t.x - ux * NODE_R, y2: t.y - uy * NODE_R,
  }
}

// ── main component ────────────────────────────────────────────────────────────
export default function TopologyMap({ risk, replicas, mitigations, traffic }) {
  const prefersReduced = PREFERS_REDUCED

  const rpsRaw = traffic?.[0]?.requests_per_sec ?? 0
  const rps = isFinite(rpsRaw) ? rpsRaw : 0
  const blockedRaw = (traffic?.[0]?.status_4xx_rate ?? 0) * rps
  const blockedPerSec = isFinite(blockedRaw) ? Math.round(blockedRaw) : 0

  const riskLevel = risk?.level ?? 'LOW'
  const isAttack  = riskLevel === 'HIGH' || riskLevel === 'CRITICAL'
  const activeMit = (mitigations || []).filter(m => m.status === 'ACTIVE').length

  // replica status map
  const replicaStatus = {}
  ;(replicas || []).forEach(r => { replicaStatus[r.replica_id] = r.status })

  // dot count per link: scale 0–10 by rps, cap at 10
  const normalDots = Math.min(10, Math.max(1, Math.round(rps / 15)))
  // attack dots on atk-ng link
  const attackDots = isAttack ? Math.min(8, Math.max(2, Math.round(rps / 20))) : 0

  // animation frame
  const [animTime, setAnimTime] = useState(0)
  const rafRef = useRef(null)
  const accRef = useRef(0)
  const lastRef = useRef(null)
  useEffect(() => {
    if (prefersReduced) return
    const frame = (ts) => {
      if (lastRef.current !== null) {
        accRef.current += (ts - lastRef.current) / 1000
      }
      lastRef.current = ts
      setAnimTime(accRef.current)
      rafRef.current = requestAnimationFrame(frame)
    }
    rafRef.current = requestAnimationFrame(frame)
    return () => { if (rafRef.current) cancelAnimationFrame(rafRef.current) }
  }, [prefersReduced])

  const t = animTime

  // speed: 0.06 at low traffic, 0.14 at high
  const dotSpeed = 0.06 + Math.min(0.08, rps * 0.0008)
  const atkSpeed = 0.10 + Math.min(0.08, rps * 0.0008)

  // build dot positions for each link
  function dotsForLink(lid, count, speed, color, opacity = 0.9) {
    const ep = linkEndpoints(lid)
    return Array.from({ length: count }, (_, i) => {
      const offset = (i / count + t * speed) % 1
      return {
        x: lerp(ep.x1, ep.x2, offset),
        y: lerp(ep.y1, ep.y2, offset),
        color,
        opacity,
      }
    })
  }

  const dots = []
  if (!prefersReduced) {
    // normal traffic dots on all non-attack links
    for (const lk of LINKS) {
      if (lk.attack) continue
      const col = lk.id === 'ct-ng' ? '#38bdf8' : '#22c55e'
      const opacity = lk.id === 'ct-ng' ? 0.5 : 0.75
      dotsForLink(lk.id, normalDots, dotSpeed, col, opacity)
        .forEach(d => dots.push({ ...d, lid: lk.id }))
    }
    // attack stream
    if (isAttack && attackDots > 0) {
      dotsForLink('atk-ng', attackDots, atkSpeed, '#ef4444', 0.9)
        .forEach(d => dots.push({ ...d, lid: 'atk-ng' }))
    }
  }

  // node captions
  const captions = {
    clients:    rps > 0 ? `${rps.toFixed(0)} req/s` : 'traffic source',
    attackers:  isAttack ? `${blockedPerSec} blocked/s` : 'quiet',
    nginx:      activeMit > 0 ? `${activeMit} limits active` : riskLevel.toLowerCase(),
    app1:       replicaStatus['app1'] ? replicaStatus['app1'].toLowerCase() : 'healthy',
    app2:       replicaStatus['app2'] ? replicaStatus['app2'].toLowerCase() : 'healthy',
    controller: activeMit > 0 ? 'mitigating' : 'monitoring',
  }

  const nginxColor = levelCol(riskLevel)
  const app1Color  = replicaCol(replicaStatus['app1'] || 'HEALTHY')
  const app2Color  = replicaCol(replicaStatus['app2'] || 'HEALTHY')
  const ctrlGlow   = activeMit > 0

  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      xmlns="http://www.w3.org/2000/svg"
      style={{ width: '100%', height: '100%', display: 'block', overflow: 'visible' }}
      aria-label="Live network topology"
    >
      <defs>
        {/* glow filters */}
        <filter id="glow-green" x="-50%" y="-50%" width="200%" height="200%">
          <feGaussianBlur stdDeviation="3" result="b"/>
          <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
        </filter>
        <filter id="glow-red" x="-50%" y="-50%" width="200%" height="200%">
          <feGaussianBlur stdDeviation="4" result="b"/>
          <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
        </filter>
        <filter id="glow-blue" x="-50%" y="-50%" width="200%" height="200%">
          <feGaussianBlur stdDeviation="3" result="b"/>
          <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
        </filter>
        <filter id="glow-ctrl" x="-60%" y="-60%" width="220%" height="220%">
          <feGaussianBlur stdDeviation="6" result="b"/>
          <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
        </filter>
        {/* blocked count badge bg */}
        <filter id="shadow-sm" x="-20%" y="-20%" width="140%" height="140%">
          <feDropShadow dx="0" dy="1" stdDeviation="2" floodColor="#000" floodOpacity="0.5"/>
        </filter>
      </defs>

      {/* ── links ── */}
      {LINKS.map(lk => {
        const ep = linkEndpoints(lk.id)
        const col = lk.attack ? '#ef4444' : lk.dashed ? '#38bdf8' : '#263247'
        const op  = lk.attack && !isAttack ? 0.15 : 1
        return (
          <line
            key={lk.id}
            x1={ep.x1} y1={ep.y1} x2={ep.x2} y2={ep.y2}
            stroke={col}
            strokeOpacity={op}
            strokeWidth={lk.attack ? 1.5 : 1.5}
            strokeDasharray={lk.dashed ? '5 4' : undefined}
          />
        )
      })}

      {/* ── dots ── */}
      {dots.map((d, i) => (
        <circle key={i} cx={d.x} cy={d.y} r={3} fill={d.color} opacity={d.opacity} />
      ))}

      {/* ── nodes ── */}

      {/* Clients */}
      <NodeCircle
        x={NODES.clients.x} y={NODES.clients.y}
        color="#38bdf8" label="Clients" caption={captions.clients}
        filter="glow-blue"
      />

      {/* Attackers — faded when no attack */}
      <NodeCircle
        x={NODES.attackers.x} y={NODES.attackers.y}
        color="#ef4444" label="Attackers" caption={captions.attackers}
        filter="glow-red"
        opacity={isAttack ? 1 : 0.3}
      />

      {/* blocked/s badge near Nginx when attack is active */}
      {isAttack && blockedPerSec > 0 && (
        <g transform={`translate(${NODES.nginx.x + 24}, ${NODES.nginx.y - 34})`}>
          <rect x={-28} y={-11} width={56} height={18} rx={5} fill="#ef444433" stroke="#ef4444" strokeWidth={0.8} filter="url(#shadow-sm)" />
          <text x={0} y={3} textAnchor="middle" fontSize={10} fill="#ef4444" fontWeight={700}>
            {blockedPerSec} blk/s
          </text>
        </g>
      )}

      {/* Nginx — shield icon, colour = risk level */}
      <NodeShield
        x={NODES.nginx.x} y={NODES.nginx.y}
        color={nginxColor} label="Nginx" caption={captions.nginx}
      />

      {/* app1 */}
      <NodeCircle
        x={NODES.app1.x} y={NODES.app1.y}
        color={app1Color} label="app1" caption={captions.app1}
        filter={app1Color === '#22c55e' ? 'glow-green' : 'glow-red'}
        restarting={replicaStatus['app1'] === 'RESTARTING'}
      />

      {/* app2 */}
      <NodeCircle
        x={NODES.app2.x} y={NODES.app2.y}
        color={app2Color} label="app2" caption={captions.app2}
        filter={app2Color === '#22c55e' ? 'glow-green' : 'glow-red'}
        restarting={replicaStatus['app2'] === 'RESTARTING'}
      />

      {/* Controller */}
      <NodeDiamond
        x={NODES.controller.x} y={NODES.controller.y}
        color="#38bdf8" label="Controller" caption={captions.controller}
        glow={ctrlGlow}
      />
    </svg>
  )
}

// ── sub-components ────────────────────────────────────────────────────────────

function NodeCircle({ x, y, color, label, caption, filter, opacity = 1, restarting = false }) {
  return (
    <g opacity={opacity}>
      <circle cx={x} cy={y} r={NODE_R} fill={`${color}1a`} stroke={color} strokeWidth={2}
        filter={filter ? `url(#${filter})` : undefined} />
      <text x={x} y={y + 4} textAnchor="middle" fontSize={11} fill={color} fontWeight={700}>{label}</text>
      {restarting && (
        <text x={x} y={y - NODE_R - 6} textAnchor="middle" fontSize={9} fill="#fbbf24">restarting</text>
      )}
      <text x={x} y={y + NODE_R + 13} textAnchor="middle" fontSize={9} fill="#94a3b8">{caption}</text>
    </g>
  )
}

function NodeShield({ x, y, color, label, caption }) {
  // Simple shield path centred at (x,y), 36px tall
  const s = 20
  const path = `M ${x} ${y - s} C ${x + s * 0.9} ${y - s} ${x + s * 0.9} ${y - s * 0.1} ${x + s * 0.9} ${y + s * 0.2}
    C ${x + s * 0.9} ${y + s * 0.6} ${x} ${y + s} ${x} ${y + s}
    C ${x} ${y + s} ${x - s * 0.9} ${y + s * 0.6} ${x - s * 0.9} ${y + s * 0.2}
    C ${x - s * 0.9} ${y - s * 0.1} ${x - s * 0.9} ${y - s} ${x} ${y - s} Z`
  return (
    <g>
      <path d={path} fill={`${color}1a`} stroke={color} strokeWidth={2} filter="url(#glow-blue)" />
      <text x={x} y={y + 5} textAnchor="middle" fontSize={11} fill={color} fontWeight={700}>{label}</text>
      <text x={x} y={y + NODE_R + 13} textAnchor="middle" fontSize={9} fill="#94a3b8">{caption}</text>
    </g>
  )
}

function NodeDiamond({ x, y, color, label, caption, glow }) {
  const s = 18
  const pts = `${x},${y - s} ${x + s},${y} ${x},${y + s} ${x - s},${y}`
  return (
    <g>
      {glow && (
        <polygon points={pts} fill={`${color}33`} stroke={color} strokeWidth={4}
          filter="url(#glow-ctrl)" opacity={0.6} />
      )}
      <polygon points={pts} fill={`${color}1a`} stroke={color} strokeWidth={2} />
      <text x={x} y={y + 4} textAnchor="middle" fontSize={9} fill={color} fontWeight={700}>{label}</text>
      <text x={x} y={y + s + 13} textAnchor="middle" fontSize={9} fill="#94a3b8">{caption}</text>
    </g>
  )
}
