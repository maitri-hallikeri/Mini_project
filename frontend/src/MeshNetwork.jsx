import { useEffect, useRef } from 'react'

/**
 * Canvas mesh-network visual for the landing hero.
 *
 * Props:
 *   density  - multiplier on the node count (default 1)
 *   className - extra class on the canvas element
 *
 * Features: drifting nodes, distance-alpha links (cyan→blue→purple gradient),
 * travelling pulses, a central shield node with expanding rings, red/green
 * pulses that travel in/out, mouse parallax, DPR capped at 2, ResizeObserver,
 * pause when hidden or off-screen, static single frame under
 * prefers-reduced-motion, full listener cleanup.
 */
export default function MeshNetwork({ density = 1, className = '' }) {
  const canvasRef = useRef(null)

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const ctx = canvas.getContext('2d')

    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    const mobile = window.matchMedia('(max-width: 899px)').matches
    const baseCount = mobile ? 30 : 70
    const nodeCount = Math.round(baseCount * density)

    // ── State ──────────────────────────────────────────────────────────────
    let W = 0, H = 0, dpr = 1
    let nodes = []
    let pulses = []       // {linkIdx, t, dir, color, speed}
    let rings = []        // {r, alpha, expanding}
    let mouse = { x: 0, y: 0, px: 0, py: 0 }
    let running = true
    let rafId = null
    let lastTime = 0

    const LINK_DIST = mobile ? 90 : 120
    const RING_MAX = 160

    // ── Init ───────────────────────────────────────────────────────────────
    function initNodes() {
      nodes = []
      for (let i = 0; i < nodeCount; i++) {
        nodes.push({
          x: Math.random() * W,
          y: Math.random() * H,
          vx: (Math.random() - 0.5) * 0.22,
          vy: (Math.random() - 0.5) * 0.22,
          r: 1.5 + Math.random() * 2,
        })
      }
    }

    function spawnRing() {
      rings.push({ r: 8, alpha: 0.45, expanding: true })
    }

    function spawnPulse() {
      if (nodes.length < 2) return
      const idx = Math.floor(Math.random() * nodes.length)
      const inbound = Math.random() < 0.4
      pulses.push({
        from: idx,
        to: inbound ? 0 : Math.floor(Math.random() * nodes.length),
        t: 0,
        inbound,
        color: inbound ? '239,68,68' : '34,197,94',
        speed: 0.008 + Math.random() * 0.01,
      })
    }

    // ── Draw helpers ───────────────────────────────────────────────────────
    function linkColor(d, max) {
      // Gradient from cyan (56,189,248) to blue to soft purple (167,139,250)
      const t = d / max
      const r = Math.round(56 + (167 - 56) * t)
      const g = Math.round(189 + (139 - 189) * t)
      const b = Math.round(248 + (250 - 248) * t)
      return [r, g, b]
    }

    function drawShield(cx, cy) {
      // Vector shield outline at the center
      const s = 26
      ctx.save()
      ctx.translate(cx, cy)
      ctx.strokeStyle = 'rgba(56,189,248,0.9)'
      ctx.lineWidth = 2.5
      ctx.lineJoin = 'round'
      ctx.shadowColor = 'rgba(56,189,248,0.6)'
      ctx.shadowBlur = 14
      ctx.beginPath()
      ctx.moveTo(0, -s)
      ctx.lineTo(s * 0.85, -s * 0.55)
      ctx.lineTo(s * 0.85, s * 0.1)
      ctx.quadraticCurveTo(s * 0.85, s * 0.7, 0, s)
      ctx.quadraticCurveTo(-s * 0.85, s * 0.7, -s * 0.85, s * 0.1)
      ctx.lineTo(-s * 0.85, -s * 0.55)
      ctx.closePath()
      ctx.stroke()
      // inner cloud
      ctx.beginPath()
      ctx.arc(-5, 2, 6, 0, Math.PI, false)
      ctx.arc(2, 2, 7, 0, Math.PI, false)
      ctx.arc(9, 4, 4, 0, Math.PI, false)
      ctx.strokeStyle = 'rgba(56,189,248,0.45)'
      ctx.lineWidth = 1.2
      ctx.stroke()
      ctx.restore()
    }

    function drawRings(cx, cy) {
      for (const ring of rings) {
        ctx.beginPath()
        ctx.arc(cx, cy, ring.r, 0, Math.PI * 2)
        ctx.strokeStyle = `rgba(56,189,248,${ring.alpha})`
        ctx.lineWidth = 1
        ctx.stroke()
      }
    }

    // ── Frame ──────────────────────────────────────────────────────────────
    function frame(time) {
      if (!running) return
      const dt = Math.min((time - lastTime) / 16.67, 3)
      lastTime = time

      // Parallax easing
      mouse.px += (mouse.x - mouse.px) * 0.04
      mouse.py += (mouse.y - mouse.py) * 0.04
      const parX = mouse.px * 14
      const parY = mouse.py * 10

      ctx.clearRect(0, 0, W, H)

      // Update nodes
      for (const n of nodes) {
        n.x += n.vx * dt
        n.y += n.vy * dt
        if (n.x < -20) n.x = W + 20
        if (n.x > W + 20) n.x = -20
        if (n.y < -20) n.y = H + 20
        if (n.y > H + 20) n.y = -20
      }

      // Links
      for (let i = 0; i < nodes.length; i++) {
        for (let j = i + 1; j < nodes.length; j++) {
          const dx = nodes[i].x - nodes[j].x
          const dy = nodes[i].y - nodes[j].y
          const d = Math.sqrt(dx * dx + dy * dy)
          if (d < LINK_DIST) {
            const [r, g, b] = linkColor(d, LINK_DIST)
            const alpha = (1 - d / LINK_DIST) * 0.5
            ctx.strokeStyle = `rgba(${r},${g},${b},${alpha})`
            ctx.lineWidth = 0.7
            ctx.beginPath()
            ctx.moveTo(nodes[i].x + parX * (nodes[i].x / W - 0.5), nodes[i].y + parY * (nodes[i].y / H - 0.5))
            ctx.lineTo(nodes[j].x + parX * (nodes[j].x / W - 0.5), nodes[j].y + parY * (nodes[j].y / H - 0.5))
            ctx.stroke()
          }
        }
      }

      // Nodes
      for (const n of nodes) {
        ctx.beginPath()
        ctx.arc(
          n.x + parX * (n.x / W - 0.5),
          n.y + parY * (n.y / H - 0.5),
          n.r, 0, Math.PI * 2,
        )
        ctx.fillStyle = 'rgba(56,189,248,0.55)'
        ctx.fill()
      }

      // Rings
      const cx = W / 2 + parX * 0.3
      const cy = H / 2 + parY * 0.3
      drawRings(cx, cy)

      // Shield
      drawShield(cx, cy)

      // Update rings
      for (const ring of rings) {
        ring.r += 0.45 * dt
        ring.alpha = Math.max(0, 0.45 * (1 - ring.r / RING_MAX))
      }
      rings = rings.filter(r => r.r < RING_MAX)

      // Pulses
      for (const p of pulses) {
        p.t += p.speed * dt
        if (p.t >= 1) continue
        const a = nodes[p.from]
        const b = nodes[p.to]
        if (!a || !b) continue
        const px = a.x + (b.x - a.x) * p.t + parX * (a.x / W - 0.5)
        const py = a.y + (b.y - a.y) * p.t + parY * (a.y / H - 0.5)
        ctx.beginPath()
        ctx.arc(px, py, 2.5, 0, Math.PI * 2)
        ctx.fillStyle = `rgba(${p.color},${1 - p.t * 0.6})`
        ctx.shadowColor = `rgba(${p.color},0.8)`
        ctx.shadowBlur = 8
        ctx.fill()
        ctx.shadowBlur = 0
      }
      pulses = pulses.filter(p => p.t < 1)

      // Spawn timers
      if (time % 2600 < 18) spawnRing()
      if (time % 900 < 16) spawnPulse()

      if (!reduced) {
        rafId = requestAnimationFrame(frame)
      }
    }

    // ── Resize ─────────────────────────────────────────────────────────────
    function resize() {
      const rect = canvas.parentElement.getBoundingClientRect()
      dpr = Math.min(window.devicePixelRatio || 1, 2)
      W = rect.width
      H = rect.height
      canvas.width = W * dpr
      canvas.height = H * dpr
      canvas.style.width = `${W}px`
      canvas.style.height = `${H}px`
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      initNodes()
      if (reduced) {
        // Draw a single static frame
        running = true
        frame(0)
        running = false
      }
    }

    const ro = new ResizeObserver(resize)
    ro.observe(canvas.parentElement)
    resize()

    // ── Visibility / intersection ─────────────────────────────────────────
    const onVis = () => {
      const visible = !document.hidden
      if (visible && !reduced && !running) {
        running = true
        lastTime = performance.now()
        rafId = requestAnimationFrame(frame)
      } else if (!visible) {
        running = false
        if (rafId) cancelAnimationFrame(rafId)
      }
    }
    document.addEventListener('visibilitychange', onVis)

    const io = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting && !reduced && !running && !document.hidden) {
        running = true
        lastTime = performance.now()
        rafId = requestAnimationFrame(frame)
      } else if (!entry.isIntersecting) {
        running = false
        if (rafId) cancelAnimationFrame(rafId)
      }
    }, { threshold: 0.05 })
    io.observe(canvas.parentElement)

    // ── Mouse parallax ─────────────────────────────────────────────────────
    const onMouse = (e) => {
      const rect = canvas.getBoundingClientRect()
      mouse.x = (e.clientX - rect.left) / rect.width - 0.5
      mouse.y = (e.clientY - rect.top) / rect.height - 0.5
    }
    window.addEventListener('mousemove', onMouse)

    // ── Start ──────────────────────────────────────────────────────────────
    if (reduced) {
      running = true
      frame(0)
      running = false
    } else if (!document.hidden) {
      lastTime = performance.now()
      rafId = requestAnimationFrame(frame)
    }

    // ── Cleanup ────────────────────────────────────────────────────────────
    return () => {
      running = false
      if (rafId) cancelAnimationFrame(rafId)
      ro.disconnect()
      io.disconnect()
      document.removeEventListener('visibilitychange', onVis)
      window.removeEventListener('mousemove', onMouse)
    }
  }, [density])

  return <canvas ref={canvasRef} className={`mesh-network ${className}`} aria-hidden="true" />
}
