import { useState, useEffect, useCallback, useRef } from 'react'
import { goTo } from './router.js'
import MeshNetwork from './MeshNetwork.jsx'
import './landing.css'

// ─── Team placeholder — edit these ───────────────────────────────────────────
const TEAM = [
  { name: 'Member 1', role: 'Traffic analysis and log parsing' },
  { name: 'Member 2', role: 'Detection, mitigation and recovery' },
  { name: 'Member 3', role: 'Backend core, API and orchestration' },
  { name: 'Member 4', role: 'Dashboard and frontend' },
]

const API = 'http://127.0.0.1:8000/api/v1'

// ─── Scroll helpers (never use href="#section") ────────────────────────────
function useSmoothScroll() {
  return useCallback((id) => {
    const el = document.getElementById(id)
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [])
}

// ─── Fade-in on scroll (IntersectionObserver) ────────────────────────────────
function useFadeInOnScroll() {
  const ref = useRef(null)
  const [visible, setVisible] = useState(false)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const obs = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) {
          setVisible(true)
          obs.disconnect()
        }
      },
      { threshold: 0.12 },
    )
    obs.observe(el)
    return () => obs.disconnect()
  }, [])
  return { ref, visible }
}

function Section({ id, children, className = '' }) {
  const { ref, visible } = useFadeInOnScroll()
  return (
    <section id={id} ref={ref} className={`landing-section ${visible ? 'fade-in' : ''} ${className}`}>
      {children}
    </section>
  )
}

// ─── Shield logo mark (SVG) ──────────────────────────────────────────────────
function ShieldMark({ size = 28 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" fill="none" aria-hidden="true">
      <path d="M16 2 L28 7 V14 C28 22 22 28 16 30 C10 28 4 22 4 14 V7 Z"
        stroke="var(--cs-accent)" strokeWidth="2" fill="rgba(56,189,248,0.08)" />
      <path d="M10 19 a6 6 0 0 1 12 0 a4 4 0 0 1 -12 0 Z"
        stroke="var(--cs-accent)" strokeWidth="1.5" fill="rgba(56,189,248,0.15)" />
      <line x1="16" y1="8" x2="16" y2="13" stroke="var(--cs-accent)" strokeWidth="1.5" />
      <circle cx="16" cy="7" r="1.5" fill="var(--cs-accent)" />
    </svg>
  )
}

// ─── Main Landing ─────────────────────────────────────────────────────────────
export default function Landing() {
  const scrollTo = useSmoothScroll()
  const [navScrolled, setNavScrolled] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)

  useEffect(() => {
    const onScroll = () => setNavScrolled(window.scrollY > 40)
    window.addEventListener('scroll', onScroll, { passive: true })
    return () => window.removeEventListener('scroll', onScroll)
  }, [])

  const goSection = (id) => {
    setMenuOpen(false)
    scrollTo(id)
  }

  const navLinks = [
    ['About', 'about'],
    ['What we do', 'what-we-do'],
    ['How it works', 'how-it-works'],
    ['Features', 'features'],
    ['Privacy', 'privacy'],
    ['Contact', 'contact'],
  ]

  return (
    <div className="landing">
      {/* ── Nav ── */}
      <nav className={`landing-nav ${navScrolled ? 'nav-scrolled' : ''}`}>
        <div className="nav-inner">
          <div className="nav-brand">
            <ShieldMark />
            <span className="brand-text">CLOUDSHIELD</span>
          </div>
          <div className="nav-links">
            {navLinks.map(([label, id]) => (
              <button key={id} onClick={() => goSection(id)}>{label}</button>
            ))}
          </div>
          <button className="pill pill-filled" onClick={() => goTo('#/dashboard')}>
            Get started
          </button>
          <button
            className={`hamburger ${menuOpen ? 'open' : ''}`}
            onClick={() => setMenuOpen(o => !o)}
            aria-label="Menu"
          >
            <span /><span /><span />
          </button>
        </div>
        {menuOpen && (
          <div className="mobile-menu">
            {navLinks.map(([label, id]) => (
              <button key={id} onClick={() => goSection(id)}>{label}</button>
            ))}
            <button className="pill pill-filled" onClick={() => goTo('#/dashboard')}>Get started</button>
          </div>
        )}
      </nav>

      {/* ── Hero ── */}
      <div className="hero">
        {/* faint mesh behind the whole hero */}
        <div className="hero-mesh-back" aria-hidden="true">
          <MeshNetwork density={0.5} className="mesh-faint" />
        </div>
        <div className="hero-left">
          <h1 className="hero-title hero-anim" style={{ animationDelay: '80ms' }}>
            CLOUDSHIELD<span className="hero-dot">.</span>
          </h1>
          <p className="hero-tagline hero-anim" style={{ animationDelay: '200ms' }}>Detect. Protect. Recover.</p>
          <p className="hero-support hero-anim" style={{ animationDelay: '320ms' }}>
            Automated DDoS defence for cloud-hosted services: detect suspicious traffic,
            mitigate it in real time, and recover failed replicas.
          </p>
          <div className="hero-buttons hero-anim" style={{ animationDelay: '440ms' }}>
            <button className="pill pill-filled pill-lg pill-pulse" onClick={() => goTo('#/dashboard')}>
              Get started
            </button>
            <button className="pill pill-outline pill-lg" onClick={() => scrollTo('how-it-works')}>
              See how it works
            </button>
          </div>
        </div>
        <div id="hero-visual" className="hero-right">
          <MeshNetwork density={1} />
        </div>
        <div className="scroll-indicator" onClick={() => scrollTo('about')}>
          <span className="scroll-arrow">▾</span>
        </div>
      </div>

      {/* ── About ── */}
      <Section id="about">
        <h2 className="sec-title">About the project</h2>
        <div className="about-grid">
          <div className="about-point">
            <div className="about-dot" />
            <p>Cloud-hosted websites are exposed to distributed denial-of-service attacks
               that exhaust bandwidth, CPU and connections until the site is unreachable.</p>
          </div>
          <div className="about-point">
            <div className="about-dot" />
            <p>High traffic alone is not an attack; flash sales and viral events also cause
               spikes. Effective detection must combine volume, distribution and timing signals.</p>
          </div>
          <div className="about-point">
            <div className="about-dot" />
            <p>Manual response is too slow. CLOUDSHIELD detects, mitigates and recovers
               automatically, and shows the evidence behind every decision.</p>
          </div>
        </div>
      </Section>

      {/* ── What we do ── */}
      <Section id="what-we-do">
        <h2 className="sec-title">What we do</h2>
        <div className="cards-4">
          <div className="feature-card">
            <h3>Monitor traffic</h3>
            <p>Reads the Nginx access log continuously and groups requests into 10-second
               windows with per-IP and per-endpoint statistics.</p>
          </div>
          <div className="feature-card">
            <h3>Score risk with evidence</h3>
            <p>Three detectors (rule thresholds, z-scores against a learned baseline, P99
               outliers) merge into one explainable 0-100 risk score.</p>
          </div>
          <div className="feature-card">
            <h3>Mitigate automatically</h3>
            <p>Rate-limits or temporarily blocks offending IPs through Nginx rules with a
               TTL, then rolls everything back once traffic returns to normal.</p>
          </div>
          <div className="feature-card">
            <h3>Recover replicas</h3>
            <p>Health checks every 2 seconds; failed containers are restarted via the
               Docker SDK and traffic is re-routed without user-visible errors.</p>
          </div>
        </div>
      </Section>

      {/* ── How it works ── */}
      <Section id="how-it-works">
        <h2 className="sec-title">How it works</h2>
        <div className="steps">
          {[
            ['01', 'Clients', 'Real and simulated users send requests through the Nginx reverse proxy.'],
            ['02', 'Nginx', 'The proxy logs every request to the access log that the backend tails.'],
            ['03', 'Detection', 'Features are extracted per window and scored by the hybrid detector.'],
            ['04', 'Mitigation', 'Nginx rate-limit and block rules are written and hot-reloaded.'],
            ['05', 'Recovery', 'Unhealthy replicas are restarted and traffic is re-balanced.'],
          ].map(([n, title, text]) => (
            <div key={n} className="step">
              <span className="step-num">{n}</span>
              <h3>{title}</h3>
              <p>{text}</p>
            </div>
          ))}
        </div>
        {/* Flow diagram */}
        <div className="flow-svg">
          <svg viewBox="0 0 800 90" width="100%" height="90" aria-hidden="true">
            {[
              ['Clients', 20], ['Nginx', 180], ['Detection', 340], ['Mitigation', 500], ['Recovery', 660],
            ].map(([label, x]) => (
              <g key={label}>
                <rect x={x} y={25} width={110} height={40} rx={8}
                  fill="rgba(56,189,248,0.08)" stroke="var(--cs-accent)" strokeWidth="1.2" />
                <text x={x + 55} y={50} textAnchor="middle" fill="var(--cs-text)" fontSize="13">{label}</text>
              </g>
            ))}
            {[135, 295, 455, 615].map((x) => (
              <g key={x}>
                <line x1={x} y1={45} x2={x + 45} y2={45} stroke="var(--cs-muted)" strokeWidth="1.5" />
                <polygon points={`${x + 45},45 ${x + 38},41 ${x + 38},49`} fill="var(--cs-muted)" />
              </g>
            ))}
          </svg>
        </div>
      </Section>

      {/* ── Features ── */}
      <Section id="features">
        <h2 className="sec-title">Features</h2>
        <div className="cards-6">
          {[
            ['Explainable risk scores', 'Every signal shows observed value, threshold or baseline, and a plain-language description.'],
            ['Reversible rate limiting', 'Soft (20 r/s) and strict (5 r/s) zones, all rules auto-expire and are rolled back after calm.'],
            ['Health checks + restart', 'Parallel 1-second probes; 3 failures trigger a Docker restart; 2 healthy checks restore.'],
            ['Live dashboard', 'Polls 10 endpoints every 2 seconds with charts, evidence, mitigations and replica status.'],
            ['Incident timeline + PDF', 'Detection, mitigation and recovery milestones with downloadable per-incident reports.'],
            ['Simulated attack lab', 'A traffic generator fakes attacker and legitimate IPs through X-Forwarded-For on localhost.'],
          ].map(([t, d]) => (
            <div key={t} className="feature-card">
              <h3>{t}</h3>
              <p>{d}</p>
            </div>
          ))}
        </div>
      </Section>

      {/* ── Live numbers ── */}
      <LiveNumbers />

      {/* ── Privacy ── */}
      <Section id="privacy">
        <h2 className="sec-title">Privacy</h2>
        <p className="privacy-text">
          CLOUDSHIELD stores request metadata (client IP, path, status, timing) in a
          local SQLite file. Nothing leaves the machine and no external services
          are called.
        </p>
      </Section>

      {/* ── Contact ── */}
      <Section id="contact">
        <h2 className="sec-title">Contact and team</h2>
        <div className="team-grid">
          {TEAM.map(m => (
            <div key={m.name} className="team-card">
              <div className="team-name">{m.name}</div>
              <div className="team-role">{m.role}</div>
            </div>
          ))}
        </div>
        <p className="honest-note">
          Lab prototype: simulated attacks on a single machine.
        </p>
      </Section>

      <footer className="landing-footer">
        <p>CLOUDSHIELD - college mini project. Lab simulation; not production-ready.</p>
      </footer>
    </div>
  )
}

// ─── Live numbers (fetch once) ───────────────────────────────────────────────
function LiveNumbers() {
  const [metrics, setMetrics] = useState(null)
  const [unreachable, setUnreachable] = useState(false)

  useEffect(() => {
    let cancelled = false
    fetch(`${API}/metrics/summary`)
      .then(r => { if (!r.ok) throw new Error(); return r.json() })
      .then(d => { if (!cancelled) setMetrics(d) })
      .catch(() => { if (!cancelled) setUnreachable(true) })
    return () => { cancelled = true }
  }, [])

  const v = (x) => x != null ? x.toFixed(1) : '-'

  return (
    <Section id="live-numbers" className="live-numbers-sec">
      <h2 className="sec-title">Live numbers</h2>
      <div className="live-grid">
        <LiveTile label="Detection latency" value={metrics ? `${v(metrics.detection_latency_s)} s` : '-'} />
        <LiveTile label="Mitigation latency" value={metrics ? `${v(metrics.mitigation_latency_s)} s` : '-'} />
        <LiveTile label="Recovery time" value={metrics ? `${v(metrics.recovery_time_s)} s` : '-'} />
        <LiveTile label="Legit success rate" value={metrics ? `${v(metrics.legit_success_rate_pct)} %` : '-'} />
      </div>
      {unreachable && (
        <p className="live-note">Backend unreachable - start the stack to see live metrics.</p>
      )}
    </Section>
  )
}

function LiveTile({ label, value }) {
  return (
    <div className="live-tile">
      <div className="live-val">{value}</div>
      <div className="live-label">{label}</div>
    </div>
  )
}
