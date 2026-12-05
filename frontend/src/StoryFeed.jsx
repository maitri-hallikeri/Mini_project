/**
 * StoryFeed — merge risk history, incident milestones, mitigations and replica
 * events into a single newest-first narrative feed, deduped across polls.
 * No new npm dependencies.
 */
import { useMemo, useState, useEffect } from 'react'

// ── helpers ───────────────────────────────────────────────────────────────────
function parseUTC(t) {
  if (!t) return null
  const s = String(t)
  return new Date(/Z$|[+-]\d{2}:\d{2}$/.test(s) ? s : s + 'Z')
}

function relTime(t) {
  const d = parseUTC(t)
  if (!d) return ''
  const diff = Math.round((Date.now() - d.getTime()) / 1000)
  if (diff < 5)    return 'just now'
  if (diff < 60)   return `${diff}s ago`
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`
  return `${Math.floor(diff / 3600)}h ago`
}

const LEVEL_COL = { LOW: '#22c55e', MEDIUM: '#f59e0b', HIGH: '#f97316', CRITICAL: '#ef4444' }
const levelCol  = l => LEVEL_COL[l] || '#94a3b8'

// ── build items from raw data ─────────────────────────────────────────────────
function buildItems(riskHistory, incidents, mitigations, replicaEvents) {
  const items = []

  // risk level changes — emit one item per window entry
  ;(riskHistory || []).forEach((r, i) => {
    const prev = riskHistory[i + 1]
    const changed = !prev || prev.level !== r.level
    if (changed) {
      items.push({
        id: `risk-${r.window_start ?? i}`,
        ts: parseUTC(r.window_start),
        icon: '🛡',
        color: levelCol(r.level),
        text: prev
          ? `Risk ${prev.level} → ${r.level} (score ${r.score?.toFixed(0) ?? '?'})`
          : `Risk level ${r.level} (score ${r.score?.toFixed(0) ?? '?'})`,
      })
    }
  })

  // incident milestones
  ;(incidents || []).forEach(inc => {
    if (inc.started_at) {
      items.push({
        id: `inc-detect-${inc.id}`,
        ts: parseUTC(inc.started_at),
        icon: '⚡',
        color: '#f97316',
        text: `Incident detected — ${inc.scenario || inc.peak_risk_level || 'DDoS'}`,
      })
    }
    if (inc.mitigated_at) {
      items.push({
        id: `inc-mit-${inc.id}`,
        ts: parseUTC(inc.mitigated_at),
        icon: '🔒',
        color: '#38bdf8',
        text: `Mitigation applied (incident #${inc.id})`,
      })
    }
    if (inc.recovered_at) {
      items.push({
        id: `inc-rec-${inc.id}`,
        ts: parseUTC(inc.recovered_at),
        icon: '✅',
        color: '#22c55e',
        text: `Incident #${inc.id} recovered`,
      })
    }
  })

  // mitigations created / expired
  ;(mitigations || []).forEach(m => {
    if (m.created_at) {
      const target = m.target ? ` on ${m.target}` : ''
      const type   = m.action_type || 'rule'
      items.push({
        id: `mit-create-${m.id}`,
        ts: parseUTC(m.created_at),
        icon: '🚫',
        color: '#f97316',
        text: `${type}${target} applied`,
      })
    }
    if ((m.status === 'EXPIRED' || m.status === 'ROLLED_BACK') && m.updated_at) {
      items.push({
        id: `mit-expire-${m.id}-${m.status}`,
        ts: parseUTC(m.updated_at),
        icon: '🔓',
        color: '#a78bfa',
        text: `${m.action_type || 'Rule'} on ${m.target || '?'} ${m.status === 'ROLLED_BACK' ? 'rolled back' : 'expired'}`,
      })
    }
  })

  // replica events
  const EV_LABEL = {
    UNHEALTHY:      (r) => `${r} went unhealthy`,
    RESTART_FAILED: (r) => `${r} restart failed`,
    RESTARTED:      (r) => `${r} restarted`,
    RESTORED:       (r) => `${r} restored to routing`,
  }
  ;(replicaEvents || []).forEach(e => {
    const ev  = e.details?.event
    const rid = e.replica_id || '?'
    const labelFn = EV_LABEL[ev]
    const text = labelFn ? labelFn(rid) : `${rid} — ${e.action || ev || 'event'}`
    const color = ev === 'RESTORED' || ev === 'RESTARTED' ? '#22c55e' : '#ef4444'
    const icon  = ev === 'RESTORED' || ev === 'RESTARTED' ? '🟢' : '🔴'
    items.push({
      id: `rev-${e.id ?? (rid + e.timestamp)}`,
      ts: parseUTC(e.timestamp),
      icon,
      color,
      text,
    })
  })

  // sort newest first, drop nulls, cap at 30
  return items
    .filter(item => item.ts !== null)
    .sort((a, b) => b.ts - a.ts)
    .slice(0, 30)
}

// ── tick hook for relative-time refresh ──────────────────────────────────────
function useTick(ms = 10000) {
  const [, set] = useState(0)
  useEffect(() => {
    const id = setInterval(() => set(n => n + 1), ms)
    return () => clearInterval(id)
  }, [ms])
}

// ── main component ────────────────────────────────────────────────────────────
export default function StoryFeed({ riskHistory, incidents, mitigations, replicaEvents }) {
  useTick(10000)

  const items = useMemo(
    () => buildItems(riskHistory, incidents, mitigations, replicaEvents),
    [riskHistory, incidents, mitigations, replicaEvents]
  )

  // The newest items appear at the top; animate each with a small index-based delay
  // so they cascade in naturally on first load and on new data.
  // No ref reads in render, no setState in effects needed.

  return (
    <section className="panel story-feed-panel">
      <h2 className="story-feed-heading">
        <span className="section-icon">📡</span> Live Story
      </h2>
      {items.length === 0 ? (
        <div className="empty-state">Waiting for events…</div>
      ) : (
        <ul className="story-list">
          {items.map((item, i) => (
            <li
              key={item.id}
              className="story-item story-item-new"
              style={{ animationDelay: `${i * 30}ms`, animationFillMode: 'both' }}
            >
              <span className="story-icon" role="img" aria-hidden="true">{item.icon}</span>
              <span className="story-text" style={{ color: item.color }}>{item.text}</span>
              <span className="story-time">{relTime(item.ts)}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
