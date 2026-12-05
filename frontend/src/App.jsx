import { useState, useEffect, useCallback, useRef } from 'react'
import {
  LineChart, Line, AreaChart, Area, XAxis, YAxis,
  CartesianGrid, Tooltip, Legend, ResponsiveContainer, ReferenceLine
} from 'recharts'
import './App.css'

// ─── constants ───────────────────────────────────────────────────────────────
const API = 'http://127.0.0.1:8000/api/v1'
const POLL_MS = 2000

// ─── helpers ─────────────────────────────────────────────────────────────────

/** Parse a timestamp string, treating strings without a timezone as UTC. */
function parseUTC(t) {
  if (!t) return null
  const s = String(t)
  // If it ends with Z or +HH:MM it already has timezone info; otherwise append Z.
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
    setData(prev => ({ ...prev, ...next }))
  }, [])

  useEffect(() => {
    poll()
    const id = setInterval(poll, POLL_MS)
    return () => clearInterval(id)
  }, [poll])

  return { data, unreachable, refresh: poll }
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
export default function App() {
  const { data, unreachable, refresh } = usePolling()
  const [toast, setToast] = useState(null)
  const [busy, setBusy] = useState({})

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

  return (
    <div className="app">
      {/* ── header ── */}
      <header className="navbar">
        <div className="logo">CLOUDSHIELD</div>
        <div className="header-controls">
          <span className={`conn-dot ${unreachable ? 'conn-bad' : 'conn-ok'}`} title={unreachable ? 'Backend unreachable' : 'Connected'} />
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
      </header>

      {unreachable && (
        <div className="unreachable-banner">⚠ Backend unreachable — showing last known data</div>
      )}
      {toast && <Toast msg={toast} onDone={() => setToast(null)} />}

      <main className="dashboard">
        {/* ── status strip ── */}
        <section className="overview-cards">
          <StatusCard title="System Status" value={sysStatus}
            color={sysStatus === 'NORMAL' ? '#4ade80' : sysStatus === 'DEGRADED' ? '#fbbf24' : '#ef4444'} />
          <div className="card">
            <h3>Current Risk</h3>
            <div className="card-row">
              <Badge label={data.risk?.level || 'No data'} color={levelColor(data.risk?.level)} />
              <span className="card-big">{fmt.score(data.risk?.score)}</span>
            </div>
            <div className="card-sub">{data.risk?.scenario || '-'}</div>
          </div>
          <div className="card">
            <h3>Active Mitigations</h3>
            <h2 className="card-big">{(data.mitigations || []).filter(m => m.status === 'ACTIVE').length}</h2>
          </div>
          <div className="card">
            <h3>Replicas Healthy</h3>
            <h2 className="card-big">
              {(data.replicas || []).filter(r => r.status === 'HEALTHY').length} / {(data.replicas || []).length || 2}
            </h2>
          </div>
        </section>

        {/* ── two-column main area ── */}
        <div className="main-grid">
          {/* left column */}
          <div className="col-left">
            <TrafficChart windows={data.traffic || []} mitigations={data.mitigations || []} />
            <RiskTimeline history={data.riskHistory || []} />
            <EvidencePanel risk={data.risk} />
          </div>
          {/* right column */}
          <div className="col-right">
            <IncidentPanel incidents={data.incidents || []} />
            <MetricsCards metrics={data.metrics} />
            <RecoveryPanel replicas={data.replicas || []} events={data.replicaEvents || []} />
          </div>
        </div>

        {/* ── full-width mitigations table ── */}
        <MitigationsTable mitigations={data.mitigations || []} />
      </main>
    </div>
  )
}

// ─── status card ─────────────────────────────────────────────────────────────
function StatusCard({ title, value, color }) {
  return (
    <div className="card">
      <h3>{title}</h3>
      <h2 style={{ color: color || '#e2e8f0' }}>{value || '-'}</h2>
    </div>
  )
}

// ─── traffic chart ───────────────────────────────────────────────────────────
function TrafficChart({ windows, mitigations }) {
  // Sort ascending by window_start so the chart reads left=oldest, right=newest.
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

  // Find the timestamp when the first ACTIVE mitigation was created
  const firstMit = mitigations
    .filter(m => m.status === 'ACTIVE' && m.created_at)
    .sort((a, b) => (parseUTC(a.created_at)?.getTime() ?? 0) - (parseUTC(b.created_at)?.getTime() ?? 0))[0]
  const mitLabel = firstMit ? fmt.ts(firstMit.created_at) : null

  return (
    <section className="panel">
      <div className="section-heading">
        <div>
          <h2>Traffic — Requests &amp; Blocked Rate</h2>
          <p>Last {data.length} windows · req/s and blocked req/s (4xx × rps)</p>
        </div>
      </div>
      {data.length === 0 ? (
        <div className="empty-state">No traffic data yet</div>
      ) : (
        <ResponsiveContainer width="100%" height={220}>
          <LineChart data={data} margin={{ top: 10, right: 20, left: 0, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#263247" />
            <XAxis dataKey="t" tick={{ fill: '#64748b', fontSize: 11 }} />
            <YAxis yAxisId="left" tick={{ fill: '#64748b', fontSize: 11 }} />
            <YAxis yAxisId="right" orientation="right" tick={{ fill: '#94a3b8', fontSize: 11 }} />
            <Tooltip contentStyle={{ background: '#111827', border: '1px solid #263247', color: '#e2e8f0' }} />
            <Legend wrapperStyle={{ color: '#94a3b8', fontSize: 12 }} />
            {mitLabel && (
              <ReferenceLine yAxisId="left" x={mitLabel} stroke="#f97316" strokeDasharray="4 2" label={{ value: 'Mitigated', fill: '#f97316', fontSize: 10 }} />
            )}
            <Line yAxisId="left" type="monotone" dataKey="rps" name="req/s" stroke="#38bdf8" dot={false} strokeWidth={2} />
            <Line yAxisId="left" type="monotone" dataKey="blocked" name="blocked/s" stroke="#ef4444" dot={false} strokeWidth={2} />
            <Line yAxisId="right" type="monotone" dataKey="latency" name="latency ms" stroke="#a78bfa" dot={false} strokeWidth={1} strokeDasharray="3 2" />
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

function RiskTimeline({ history }) {
  const data = [...history].reverse().map(r => ({
    t: fmt.ts(r.window_start),
    score: r.score != null ? +r.score.toFixed(1) : 0,
    level: r.level,
    fill: levelColor(r.level),
  }))

  const CustomDot = RiskCustomDot

  return (
    <section className="panel">
      <h2>Risk Timeline</h2>
      <p className="section-sub">Last {data.length} windows · coloured by risk level</p>
      {data.length === 0 ? (
        <div className="empty-state">No risk history yet</div>
      ) : (
        <ResponsiveContainer width="100%" height={160}>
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
            <Area type="monotone" dataKey="score" stroke="#38bdf8" fill="url(#scoreGrad)" dot={<CustomDot />} />
          </AreaChart>
        </ResponsiveContainer>
      )}
    </section>
  )
}

// ─── evidence panel ───────────────────────────────────────────────────────────
function EvidencePanel({ risk }) {
  if (!risk) return (
    <section className="panel">
      <h2>Evidence — Why This Score</h2>
      <div className="empty-state">No current assessment</div>
    </section>
  )
  const triggered = (risk.signals || []).filter(s => s.triggered)
  const others = (risk.signals || []).filter(s => !s.triggered)

  return (
    <section className="panel">
      <h2>Evidence — Why This Score</h2>
      <div className="evidence-meta">
        <span>Detectors: {(risk.detectors_used || []).join(', ') || '-'}</span>
      </div>
      {triggered.length === 0 && <div className="empty-state">No signals triggered</div>}
      {triggered.length > 0 && (
        <>
          <div className="evidence-label">Triggered signals</div>
          {triggered.map((s, i) => (
            <SignalRow key={i} s={s} />
          ))}
        </>
      )}
      {others.length > 0 && (
        <>
          <div className="evidence-label dim">Other signals (not triggered)</div>
          {others.map((s, i) => <SignalRow key={i} s={s} dim />)}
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
      <div className="section-heading"><div><h2>Mitigations</h2><p>ACTIVE actions first</p></div></div>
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
      <h2>Replica Recovery</h2>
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
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
        <h2>Incident</h2>
        {latestId && (
          <a
            href={`${API}/incidents/latest/report.pdf`}
            download
            style={{ fontSize: 12, color: '#38bdf8', textDecoration: 'none', border: '1px solid #38bdf844', borderRadius: 4, padding: '2px 8px' }}
          >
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
                  <a
                    href={`${API}/incidents/${inc.id}/report.pdf`}
                    download
                    style={{ fontSize: 11, color: '#38bdf8', textDecoration: 'none', marginLeft: 4 }}
                  >PDF</a>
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
      <h2>Metrics</h2>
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
