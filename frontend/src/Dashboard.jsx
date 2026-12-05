import { useState, useEffect, useCallback, useRef } from 'react'
import {
  LineChart, Line, AreaChart, Area, XAxis, YAxis,
  CartesianGrid, Tooltip, Legend, ResponsiveContainer, ReferenceLine
} from 'recharts'
import {
  Activity, FileText, TrendingUp, Search, Ban, ServerCog, BarChart3
} from 'lucide-react'
import { goTo } from './router.js'
import TopologyMap from './TopologyMap.jsx'
import StoryFeed from './StoryFeed.jsx'
import './App.css'

// ─── constants ───────────────────────────────────────────────────────────────
const API = 'http://127.0.0.1:8000/api/v1'
const POLL_MS = 2000

// ─── helpers ─────────────────────────────────────────────────────────────────

function parseUTC(t) {
  if (!t) return null
  const s = String(t)
  return new Date(/Z$|[+-]\d{2}:\d{2}$/.test(s) ? s : s + 'Z')
}

const fmt = {
  level: (l) => l ?? '-',
  score: (s) => s != null ? s.toFixed(1) : '-',
  secs: (s) => s != null ? `${s.toFixed(1)} s` : '-',
  pct: (p) => p != null ? `${p.toFixed(1)} %` : '-',
  num: (n) => n != null ? String(n) : '-',
  ts: (t) => { const d = parseUTC(t); return d ? d.toLocaleTimeString() : '-' },
  relTime: (t) => {
    const d = parseUTC(t)
    if (!d) return ''
    const diff = Math.round((Date.now() - d.getTime()) / 1000)
    if (diff < 60) return `${diff}s ago`
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`
    return `${Math.floor(diff / 3600)}h ago`
  },
  expiresIn: (t) => {
    const d = parseUTC(t)
    if (!d) return '-'
    const diff = Math.round((d.getTime() - Date.now()) / 1000)
    if (diff <= 0) return 'expired'
    if (diff < 60) return `${diff}s`
    return `${Math.floor(diff / 60)}m ${diff % 60}s`
  },
}

const LEVEL_COLOR = { LOW: '#4ade80', MEDIUM: '#fbbf24', HIGH: '#f97316', CRITICAL: '#ef4444' }
const STATUS_COLOR = {
  ACTIVE: '#38bdf8', EXPIRED: '#64748b', ROLLED_BACK: '#a78bfa', FAILED: '#ef4444',
  HEALTHY: '#4ade80', UNHEALTHY: '#f97316', RESTARTING: '#fbbf24', DEGRADED: '#ef4444',
  OPEN: '#f97316', CLOSED: '#4ade80',
}
const levelColor = (l) => LEVEL_COLOR[l] || '#94a3b8'
const statusColor = (s) => STATUS_COLOR[s] || '#94a3b8'

function Badge({ label, color }) {
  const c = color || '#94a3b8'
  return (
    <span className="badge" style={{ background: `${c}22`, color: c, border: `1px solid ${c}66` }}>
      {label || '-'}
    </span>
  )
}

function Toast({ msg, onDone }) {
  useEffect(() => {
    const t = setTimeout(onDone, 3000)
    return () => clearTimeout(t)
  }, [onDone])
  return <div className="toast">{msg}</div>
}

// ─── count-up animation hook (no library) ────────────────────────────────────
function useCountUp(target, duration = 500) {
  const [display, setDisplay] = useState(target)
  const prevRef = useRef(target)

  useEffect(() => {
    if (prevRef.current === target) return
    const from = prevRef.current
    const start = performance.now()
    let raf

    const tick = (now) => {
      const elapsed = now - start
      if (elapsed >= duration) {
        setDisplay(target)
        prevRef.current = target
        return
      }
      const t = elapsed / duration
      const eased = 1 - (1 - t) * (1 - t)  // ease-out quad
      setDisplay(from + (target - from) * eased)
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [target, duration])

  return display
}

// ─── AnimatedNumber component ────────────────────────────────────────────────
function AnimatedNumber({ value, format = (v) => v }) {
  const animated = useCountUp(value)
  return <>{format(animated)}</>
}

// ─── chart animation hook: animate only on first render ─────────────────────
function useFirstRender() {
  const [animate, setAnimate] = useState(true)
  const timerRef = useRef(null)
  useEffect(() => {
    timerRef.current = setTimeout(() => setAnimate(false), 1500)
    return () => { if (timerRef.current) clearTimeout(timerRef.current) }
  }, [])
  return animate
}

// ─── fetching ────────────────────────────────────────────────────────────────
async function apiFetch(path) {
  const r = await fetch(`${API}${path}`)
  if (!r.ok) throw new Error(`${r.status}`)
  return r.json()
}

async function apiPost(path, body) {
  const r = await fetch(`${API}${path}`, {
    method: 'POST',
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  if (!r.ok) throw new Error(`${r.status}`)
  return r.json()
}

// ─── top-level data hook ─────────────────────────────────────────────────────
function usePolling() {
  const [data, setData] = useState({
    health: null, risk: null, riskHistory: [], traffic: [],
    mitigations: [], replicas: [], replicaEvents: [],
    incidents: [], metrics: null, protection: null,
  })
  const [unreachable, setUnreachable] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const lastGood = useRef({})

  const poll = useCallback(async () => {
    const endpoints = [
      ['health', '/health'],
      ['risk', '/risk/current'],
      ['riskHistory', '/risk/history?limit=30'],
      ['traffic', '/traffic/windows?limit=30'],
      ['mitigations', '/mitigations'],
      ['replicas', '/replicas'],
      ['replicaEvents', '/replicas/events?limit=50'],
      ['incidents', '/incidents?limit=20'],
      ['metrics', '/metrics/summary'],
      ['protection', '/demo/protection'],
    ]
    const results = await Promise.allSettled(
      endpoints.map(([, path]) => apiFetch(path))
    )
    const next = {}
    let anyOk = false
    results.forEach((res, i) => {
      const key = endpoints[i][0]
      if (res.status === 'fulfilled') {
        next[key] = res.value
        lastGood.current[key] = res.value
        anyOk = true
      } else {
        next[key] = lastGood.current[key] ?? null
      }
    })
    setUnreachable(!anyOk)
    setLoaded(true)
    setData(prev => ({ ...prev, ...next }))
  }, [])

  useEffect(() => {
    poll()
    const id = setInterval(poll, POLL_MS)
    return () => clearInterval(id)
  }, [poll])

  return { data, unreachable, loaded, refresh: poll }
}

// ─── derived status ───────────────────────────────────────────────────────────
function systemStatus(data) {
  const openIncident = (data.incidents || []).find(i => i.status === 'OPEN')
  const riskLevel = data.risk?.level
  if (openIncident || riskLevel === 'HIGH' || riskLevel === 'CRITICAL') return 'ATTACK IN PROGRESS'
  const degraded = (data.replicas || []).some(r => r.status !== 'HEALTHY')
  if (degraded) return 'DEGRADED'
  return 'NORMAL'
}

// ─── main app ─────────────────────────────────────────────────────────────────
export default function Dashboard() {
  const { data, unreachable, loaded, refresh } = usePolling()
  const [toast, setToast] = useState(null)
  const [busy, setBusy] = useState({})
  const [presenter, setPresenter] = useState(false)
  const animateChart = useFirstRender()

  // Toggle presenter mode with key P
  useEffect(() => {
    const onKey = (e) => {
      if (e.key === 'p' || e.key === 'P') {
        setPresenter(p => !p)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const act = useCallback(async (key, fn, msg) => {
    setBusy(b => ({ ...b, [key]: true }))
    try {
      await fn()
      setToast(`✓ ${msg}`)
      await refresh()
    } catch (e) {
      setToast(`✗ ${msg}: ${e.message}`)
    } finally {
      setBusy(b => ({ ...b, [key]: false }))
    }
  }, [refresh])

  const protEnabled = data.protection?.protection_enabled ?? true
  const sysStatus = systemStatus(data)
  const activeMitigations = (data.mitigations || []).filter(m => m.status === 'ACTIVE').length

  const statusClass = sysStatus === 'ATTACK IN PROGRESS' ? 'status-attack'
    : sysStatus === 'NORMAL' ? 'status-normal' : ''

  return (
    <div className={`app dashboard-enter ${presenter ? 'presenter-mode' : ''}`}>
      {/* ── header ── */}
      <header className="navbar">
        <div className="nav-left">
          <button
            className="logo"
            style={{ textDecoration: 'none', background: 'none', border: 'none', cursor: 'pointer', font: 'inherit' }}
            onClick={() => goTo('#/')}
            title="Back to home"
          >CLOUDSHIELD</button>
        </div>
        <div className="header-controls">
          <span className={`conn-dot ${unreachable ? 'conn-bad' : 'conn-ok'}`}
            title={unreachable ? 'Backend unreachable' : 'Connected'} />
          <button
            className="btn-presenter"
            onClick={() => setPresenter(p => !p)}
            title="Toggle presenter mode (key P)"
          >
            Presenter
          </button>
          <div className="demo-controls">
            <button
              className={`btn-toggle ${protEnabled ? 'btn-on' : 'btn-off'}`}
              disabled={!!busy.prot}
              onClick={() => act('prot', () => apiPost('/demo/protection', { enabled: !protEnabled }), `Protection ${!protEnabled ? 'ON' : 'OFF'}`)}
            >
              {busy.prot ? '…' : `Protection ${protEnabled ? 'ON' : 'OFF'}`}
            </button>
            <button className="btn-action" disabled={!!busy.reset} onClick={() => act('reset', () => apiPost('/demo/reset?clear_history=true'), 'Demo reset')}>
              {busy.reset ? '…' : 'Reset demo'}
            </button>
            <button className="btn-warn" disabled={!!busy.fail1} onClick={() => act('fail1', () => apiPost('/demo/replicas/app1/fail'), 'app1 fail triggered')}>
              {busy.fail1 ? '…' : 'Fail app1'}
            </button>
            <button className="btn-action" disabled={!!busy.rec1} onClick={() => act('rec1', () => apiPost('/demo/replicas/app1/recover'), 'app1 recovery triggered')}>
              {busy.rec1 ? '…' : 'Recover app1'}
            </button>
          </div>
        </div>
      </header>

      {unreachable && (
        <div className="unreachable-banner">⚠ Backend unreachable — showing last known data</div>
      )}
      {toast && <Toast msg={toast} onDone={() => setToast(null)} />}

      <main className="dashboard">
        {!loaded ? (
          /* ── shimmer skeleton while first data loads ── */
          <div className="skeleton-grid">
            <div className="skeleton" style={{ height: 80 }} />
            <div className="skeleton" style={{ height: 260 }} />
            <div className="skeleton" style={{ height: 180 }} />
          </div>
        ) : (
          <>
            {/* ── live topology + story feed ── */}
            <div className="top-row panel-enter" style={{ '--stagger': 0 }}>
              <div className="panel topology-panel">
                <h2>
                  <span className="section-icon" style={{ color: 'var(--cs-accent)' }}>
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                      strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <circle cx="12" cy="5" r="3"/><circle cx="5" cy="19" r="3"/>
                      <circle cx="19" cy="19" r="3"/><line x1="12" y1="8" x2="5" y2="16"/>
                      <line x1="12" y1="8" x2="19" y2="16"/>
                    </svg>
                  </span>{' '}
                  Live Topology
                </h2>
                <div className="topology-svg-wrap">
                  <TopologyMap
                    risk={data.risk}
                    replicas={data.replicas || []}
                    mitigations={data.mitigations || []}
                    traffic={data.traffic?.length ? [data.traffic[data.traffic.length - 1]] : []}
                  />
                </div>
              </div>
              <StoryFeed
                riskHistory={data.riskHistory || []}
                incidents={data.incidents || []}
                mitigations={data.mitigations || []}
                replicaEvents={data.replicaEvents || []}
              />
            </div>

            {/* ── status strip ── */}
            <section className="overview-cards panel-enter" style={{ '--stagger': 1 }}>
              <div className="card">
                <h3>System Status</h3>
                <h2 className={`card-big ${statusClass}`}>{sysStatus}</h2>
              </div>
              <div className="card">
                <h3>Current Risk</h3>
                <div className="card-row">
                  <Badge label={data.risk?.level || 'No data'} color={levelColor(data.risk?.level)} />
                  <span className="card-big">
                    <AnimatedNumber value={data.risk?.score ?? 0} format={(v) => v.toFixed(1)} />
                  </span>
                </div>
                <div className="card-sub">{data.risk?.scenario || '-'}</div>
              </div>
              <div className="card">
                <h3>Active Mitigations</h3>
                <h2 className="card-big">
                  <AnimatedNumber value={activeMitigations} format={(v) => String(Math.round(v))} />
                </h2>
              </div>
              <div className="card">
                <h3>Replicas Healthy</h3>
                <h2 className="card-big">
                  <AnimatedNumber
                    value={(data.replicas || []).filter(r => r.status === 'HEALTHY').length}
                    format={(v) => `${Math.round(v)} / ${(data.replicas || []).length || 2}`}
                  />
                </h2>
              </div>
            </section>

            {/* ── two-column main area ── */}
            <div className="main-grid">
              <div className="col-left">
                <div className="panel-enter" style={{ '--stagger': 3 }}>
                  <TrafficChart windows={data.traffic || []} mitigations={data.mitigations || []} animate={animateChart} />
                </div>
                <div className="panel-enter" style={{ '--stagger': 4 }}>
                  <RiskTimeline history={data.riskHistory || []} animate={animateChart} />
                </div>
                <div className="panel-enter" style={{ '--stagger': 5 }}>
                  <EvidencePanel risk={data.risk} />
                </div>
              </div>
              <div className="col-right">
                <div className="panel-enter" style={{ '--stagger': 6 }}>
                  <IncidentPanel incidents={data.incidents || []} />
                </div>
                <div className="panel-enter" style={{ '--stagger': 7 }}>
                  <MetricsCards metrics={data.metrics} />
                </div>
                <div className="panel-enter" style={{ '--stagger': 8 }}>
                  <RecoveryPanel replicas={data.replicas || []} events={data.replicaEvents || []} />
                </div>
              </div>
            </div>

            {/* ── full-width mitigations table ── */}
            <div className="panel-enter" style={{ '--stagger': 9 }}>
              <MitigationsTable mitigations={data.mitigations || []} />
            </div>
          </>
        )}
      </main>
    </div>
  )
}

// ─── status card ─────────────────────────────────────────────────────────────
// (inline in App above)

// ─── traffic chart ───────────────────────────────────────────────────────────
function TrafficChart({ windows, mitigations, animate }) {
  const sorted = [...windows].sort((a, b) => {
    const da = parseUTC(a.window_start), db = parseUTC(b.window_start)
    if (!da || !db) return 0
    return da.getTime() - db.getTime()
  })
  const data = sorted.map(w => ({
    t: fmt.ts(w.window_start),
    rps: w.requests_per_sec != null ? +w.requests_per_sec.toFixed(2) : 0,
    blocked: (w.status_4xx_rate != null && w.requests_per_sec != null)
      ? +(w.status_4xx_rate * w.requests_per_sec).toFixed(2) : 0,
    latency: w.avg_latency_ms != null ? +w.avg_latency_ms.toFixed(1) : null,
  }))

  const firstMit = mitigations
    .filter(m => m.status === 'ACTIVE' && m.created_at)
    .sort((a, b) => (parseUTC(a.created_at)?.getTime() ?? 0) - (parseUTC(b.created_at)?.getTime() ?? 0))[0]
  const mitLabel = firstMit ? fmt.ts(firstMit.created_at) : null

  return (
    <section className="panel">
      <div className="section-heading">
        <div>
          <h2><TrendingUp size={16} className="section-icon" /> Traffic — Requests &amp; Blocked Rate</h2>
          <p>Last {data.length} windows · req/s and blocked req/s (4xx × rps)</p>
        </div>
      </div>
      {data.length === 0 ? (
        <div className="empty-state">No traffic data yet</div>
      ) : (
        <ResponsiveContainer width="100%" height={240}>
          <LineChart data={data} margin={{ top: 10, right: 20, left: 0, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#263247" />
            <XAxis dataKey="t" tick={{ fill: '#64748b', fontSize: 11 }} />
            <YAxis yAxisId="left" tick={{ fill: '#64748b', fontSize: 11 }} />
            <YAxis yAxisId="right" orientation="right" tick={{ fill: '#94a3b8', fontSize: 11 }} />
            <Tooltip contentStyle={{ background: '#111827', border: '1px solid #263247', color: '#e2e8f0' }} />
            <Legend wrapperStyle={{ color: '#94a3b8', fontSize: 12 }} />
            {mitLabel && (
              <ReferenceLine yAxisId="left" x={mitLabel} stroke="#f97316" strokeDasharray="4 2"
                label={{ value: 'Mitigated', fill: '#f97316', fontSize: 10 }} />
            )}
            <Line yAxisId="left" type="monotone" dataKey="rps" name="req/s"
              stroke="#38bdf8" dot={false} strokeWidth={2} isAnimationActive={animate} />
            <Line yAxisId="left" type="monotone" dataKey="blocked" name="blocked/s"
              stroke="#ef4444" dot={false} strokeWidth={2} isAnimationActive={animate} />
            <Line yAxisId="right" type="monotone" dataKey="latency" name="latency ms"
              stroke="#a78bfa" dot={false} strokeWidth={1} strokeDasharray="3 2" isAnimationActive={animate} />
          </LineChart>
        </ResponsiveContainer>
      )}
    </section>
  )
}

// ─── risk timeline ────────────────────────────────────────────────────────────
function RiskCustomDot({ cx, cy, payload }) {
  if (cx == null || cy == null) return null
  return <circle cx={cx} cy={cy} r={4} fill={levelColor(payload?.level)} stroke="none" />
}

function RiskTimeline({ history, animate }) {
  const data = [...history].reverse().map(r => ({
    t: fmt.ts(r.window_start),
    score: r.score != null ? +r.score.toFixed(1) : 0,
    level: r.level,
  }))

  return (
    <section className="panel">
      <h2><Activity size={16} className="section-icon" /> Risk Timeline</h2>
      <p className="section-sub">Last {data.length} windows · coloured by risk level</p>
      {data.length === 0 ? (
        <div className="empty-state">No risk history yet</div>
      ) : (
        <ResponsiveContainer width="100%" height={180}>
          <AreaChart data={data} margin={{ top: 8, right: 20, left: 0, bottom: 0 }}>
            <defs>
              <linearGradient id="scoreGrad" x1="0" y1="0" x2="0" y2="1">
                <stop offset="5%" stopColor="#38bdf8" stopOpacity={0.3} />
                <stop offset="95%" stopColor="#38bdf8" stopOpacity={0} />
              </linearGradient>
            </defs>
            <CartesianGrid strokeDasharray="3 3" stroke="#263247" />
            <XAxis dataKey="t" tick={{ fill: '#64748b', fontSize: 11 }} />
            <YAxis domain={[0, 100]} tick={{ fill: '#64748b', fontSize: 11 }} />
            <Tooltip contentStyle={{ background: '#111827', border: '1px solid #263247', color: '#e2e8f0' }}
              formatter={(v, _n, props) => [v, `Score (${props?.payload?.level ?? ''})`]} />
            <Area type="monotone" dataKey="score" stroke="#38bdf8" fill="url(#scoreGrad)"
              dot={<RiskCustomDot />} isAnimationActive={animate} />
          </AreaChart>
        </ResponsiveContainer>
      )}
    </section>
  )
}

// ─── evidence panel ───────────────────────────────────────────────────────────
function EvidencePanel({ risk }) {
  return (
    <section className="panel">
      <h2><Search size={16} className="section-icon" /> Evidence — Why This Score</h2>
      {!risk ? (
        <div className="empty-state">No current assessment</div>
      ) : (
        <>
          <div className="evidence-meta">
            <span>Detectors: {(risk.detectors_used || []).join(', ') || '-'}</span>
          </div>
          {((risk.signals || []).filter(s => s.triggered)).length === 0 && (
            <div className="empty-state">No signals triggered</div>
          )}
          {(risk.signals || []).filter(s => s.triggered).length > 0 && (
            <>
              <div className="evidence-label">Triggered signals</div>
              {(risk.signals || []).filter(s => s.triggered).map((s, i) => (
                <SignalRow key={i} s={s} />
              ))}
            </>
          )}
          {(risk.signals || []).filter(s => !s.triggered).length > 0 && (
            <>
              <div className="evidence-label dim">Other signals (not triggered)</div>
              {(risk.signals || []).filter(s => !s.triggered).map((s, i) => (
                <SignalRow key={i} s={s} dim />
              ))}
            </>
          )}
          {(risk.offending_ips || []).length > 0 && (
            <div className="chip-row">
              <span className="chip-label">IPs:</span>
              {risk.offending_ips.map(ip => <span key={ip} className="chip chip-red">{ip}</span>)}
            </div>
          )}
          {(risk.offending_endpoints || []).length > 0 && (
            <div className="chip-row">
              <span className="chip-label">Endpoints:</span>
              {risk.offending_endpoints.map(ep => <span key={ep} className="chip chip-orange">{ep}</span>)}
            </div>
          )}
        </>
      )}
    </section>
  )
}

function SignalRow({ s, dim }) {
  const obs = s.observed_value != null ? s.observed_value.toFixed(3) : '-'
  const ref = s.baseline_value != null ? `baseline ${s.baseline_value.toFixed(3)}` :
    s.threshold != null ? `threshold ${s.threshold}` : ''
  return (
    <div className={`signal-row ${dim ? 'dim' : ''}`}>
      <span className="signal-name">{s.name}</span>
      <span className="signal-val">{obs} {ref && <span className="dim">vs {ref}</span>}</span>
      <span className="signal-desc">{s.description || ''}</span>
    </div>
  )
}

// ─── mitigations table ────────────────────────────────────────────────────────
function MitigationsTable({ mitigations }) {
  const sorted = [...mitigations].sort((a, b) => {
    if (a.status === 'ACTIVE' && b.status !== 'ACTIVE') return -1
    if (b.status === 'ACTIVE' && a.status !== 'ACTIVE') return 1
    return 0
  })
  return (
    <section className="panel mit-table-section">
      <div className="section-heading">
        <div>
          <h2><Ban size={16} className="section-icon" /> Mitigations</h2>
          <p>ACTIVE actions first</p>
        </div>
      </div>
      <div className="table-container">
        <table>
          <thead>
            <tr>
              <th>Type</th><th>Target</th><th>Status</th>
              <th>Risk Level</th><th>Reason</th><th>Created</th><th>Expires in</th>
            </tr>
          </thead>
          <tbody>
            {sorted.length === 0 ? (
              <tr><td colSpan={7} className="empty-table">No mitigations</td></tr>
            ) : sorted.map(m => (
              <tr key={m.id}>
                <td><code>{m.action_type || '-'}</code></td>
                <td>{m.target || '-'}</td>
                <td><Badge label={m.status} color={statusColor(m.status)} /></td>
                <td><Badge label={m.risk_level} color={levelColor(m.risk_level)} /></td>
                <td className="reason-cell">{m.reason || '-'}</td>
                <td>{fmt.ts(m.created_at)}</td>
                <td><ExpiresIn ts={m.expires_at} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}

function ExpiresIn({ ts }) {
  const calc = useCallback(() => fmt.expiresIn(ts), [ts])
  const [label, setLabel] = useState(calc)
  useEffect(() => {
    const id = setInterval(() => setLabel(calc()), 1000)
    return () => clearInterval(id)
  }, [calc])
  return <span>{label}</span>
}

// ─── recovery panel ───────────────────────────────────────────────────────────
function RecoveryPanel({ replicas, events }) {
  const ACTION_LABEL = {
    RESTART: 'Restarting',
    REMOVE_FROM_ROUTING: 'Removed from routing',
    RESTORE_ROUTING: 'Restored to routing',
  }
  const eventLabel = (e) => {
    const ev = e.details?.event
    if (ev === 'UNHEALTHY') return `${e.replica_id} unhealthy`
    if (ev === 'RESTART_FAILED') return `${e.replica_id} restart failed`
    if (ev === 'RESTARTED') return `${e.replica_id} restarted`
    if (ev === 'RESTORED') return `${e.replica_id} restored`
    const a = ACTION_LABEL[e.action] || e.action
    return `${e.replica_id} — ${a}${e.success === false ? ' (failed)' : ''}`
  }

  return (
    <section className="panel">
      <h2><ServerCog size={16} className="section-icon" /> Replica Recovery</h2>
      {replicas.length === 0 ? (
        <div className="empty-state">No replica data</div>
      ) : (
        <div className="replica-cards">
          {replicas.map(r => (
            <div key={r.replica_id} className="replica-card">
              <div className="replica-name">{r.replica_id}</div>
              <Badge label={r.status} color={statusColor(r.status)} />
              <div className="replica-meta">Failures: {r.consecutive_failures ?? 0}</div>
              <div className="replica-meta">Last check: {r.last_check ? fmt.relTime(r.last_check) : '—'}</div>
              {r.last_event && <div className="replica-meta">Last event: {r.last_event}</div>}
            </div>
          ))}
        </div>
      )}
      <div className="event-timeline">
        <div className="evidence-label">Recent events</div>
        {events.length === 0 ? <div className="empty-state">No events yet</div> : (
          events.slice(0, 15).map((e, i) => (
            <div key={e.id ?? i} className={`event-row ${e.success === false ? 'event-fail' : 'event-ok'}`}>
              <span className="event-time">{fmt.relTime(e.timestamp)}</span>
              <span className="event-msg">{eventLabel(e)}</span>
            </div>
          ))
        )}
      </div>
    </section>
  )
}

// ─── incident panel ───────────────────────────────────────────────────────────
function IncidentPanel({ incidents }) {
  const open = incidents.find(i => i.status === 'OPEN')
  const closed = incidents.filter(i => i.status !== 'OPEN').slice(0, 5)
  const show = open || incidents[0]
  const latestId = incidents[0]?.id

  return (
    <section className="panel">
      <div className="panel-title-row">
        <h2><FileText size={16} className="section-icon" /> Incident</h2>
        {latestId && (
          <a className="pdf-link" href={`${API}/incidents/latest/report.pdf`} download>
            Download PDF report
          </a>
        )}
      </div>
      {!show ? (
        <div className="empty-state">No incidents recorded</div>
      ) : (
        <>
          <IncidentTimeline inc={show} />
          {closed.length > 0 && (
            <>
              <div className="evidence-label dim" style={{ marginTop: 16 }}>Earlier incidents</div>
              {closed.map(inc => (
                <div key={inc.id} className="incident-row">
                  <Badge label={inc.status} color={statusColor(inc.status)} />
                  <Badge label={inc.peak_risk_level} color={levelColor(inc.peak_risk_level)} />
                  <span>{fmt.ts(inc.started_at)}</span>
                  <span className="dim">{inc.scenario || '-'}</span>
                  <a className="pdf-link-sm" href={`${API}/incidents/${inc.id}/report.pdf`} download>PDF</a>
                </div>
              ))}
            </>
          )}
        </>
      )}
    </section>
  )
}

function IncidentTimeline({ inc }) {
  const milestones = [
    { label: 'Detected', time: inc.detected_at, latency: inc.detection_latency_s != null ? `+${inc.detection_latency_s.toFixed(1)}s` : null },
    { label: 'Mitigated', time: inc.mitigated_at, latency: inc.mitigation_latency_s != null ? `+${inc.mitigation_latency_s.toFixed(1)}s` : null },
    { label: 'Recovered', time: inc.recovered_at, latency: inc.recovery_time_s != null ? `+${inc.recovery_time_s.toFixed(1)}s` : null },
  ]
  const ips = inc.offending_ips || []

  return (
    <div className="incident-block">
      <div className="incident-header">
        <Badge label={inc.status} color={statusColor(inc.status)} />
        <Badge label={inc.peak_risk_level} color={levelColor(inc.peak_risk_level)} />
        <span className="dim">{inc.scenario || '-'}</span>
        {inc.peak_score != null && <span className="dim">score {inc.peak_score.toFixed(1)}</span>}
      </div>
      <div className="milestone-track">
        {milestones.map((m, i) => (
          <div key={i} className={`milestone ${m.time ? 'done' : 'pending'}`}>
            <div className="ms-dot" />
            {i < milestones.length - 1 && <div className="ms-line" />}
            <div className="ms-label">{m.label}</div>
            <div className="ms-time">{m.time ? fmt.ts(m.time) : '—'}</div>
            {m.latency && <div className="ms-delta">{m.latency}</div>}
          </div>
        ))}
      </div>
      {ips.length > 0 && (
        <div className="chip-row">
          {ips.map(ip => <span key={ip} className="chip chip-red">{ip}</span>)}
        </div>
      )}
    </div>
  )
}

// ─── metrics cards ────────────────────────────────────────────────────────────
function MetricsCards({ metrics }) {
  const cards = [
    { label: 'Incidents', value: metrics?.incident_count != null ? String(metrics.incident_count) : '-' },
    { label: 'Detection latency', value: fmt.secs(metrics?.detection_latency_s) },
    { label: 'Mitigation latency', value: fmt.secs(metrics?.mitigation_latency_s) },
    { label: 'Recovery (detect→rules restored)', value: fmt.secs(metrics?.recovery_time_s) },
    { label: 'Availability', value: fmt.pct(metrics?.availability_pct) },
    { label: 'Legit success rate', value: fmt.pct(metrics?.legit_success_rate_pct) },
  ]
  return (
    <section className="panel">
      <h2><BarChart3 size={16} className="section-icon" /> Metrics</h2>
      <div className="metrics-grid">
        {cards.map(c => (
          <div key={c.label} className="metric-card">
            <div className="metric-label">{c.label}</div>
            <div className="metric-val">{c.value}</div>
          </div>
        ))}
      </div>
    </section>
  )
}
