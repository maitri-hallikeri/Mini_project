/**
 * MeshNetwork.jsx — Vibrant full-hero canvas mesh for CLOUDSHIELD landing.
 *
 * The canvas is positioned absolute filling the whole hero section,
 * pointer-events none, z-index 0.  Landing.jsx sets position:relative on .hero.
 *
 * All tuning knobs are in CONFIG below.
 */
import { useEffect, useRef } from 'react'

// ─── CONFIG ──────────────────────────────────────────────────────────────────
const CONFIG = {
  // Colour palette  — 24 steps, hue band purple→orange→green + magenta variation
  PALETTE_STEPS:    24,          // number of discrete colours in the gradient ring
  BASE_HUES:        [280, 32, 158, 320],  // purple, orange, green, magenta anchor hues
  SATURATION:       90,          // % saturation for palette colours
  LIGHTNESS:        62,          // % lightness for palette colours

  // Nodes
  SQ_PER_NODE:      13000,       // px² per node — fewer nodes on smaller heroes
  NODE_MIN:         45,          // absolute floor
  NODE_MAX:         130,         // absolute ceiling
  NODE_R_MIN:       1.5,         // min node radius (px, logical)
  NODE_R_MAX:       3.5,         // max node radius (px, logical)
  TWINKLE_SPEED:    0.0012,      // radians/ms per node (phase drift)

  // Links
  LINK_DIST:        145,         // max distance for a link (px, logical)
  MAX_LINKS:        4,           // max links per node
  GRID_REBUILD:     8,           // frames between spatial-grid rebuilds
  LINK_ALPHA_NEAR:  0.55,        // alpha at d=0
  LINK_ALPHA_FAR:   0.25,        // alpha at d=LINK_DIST
  LINK_WIDTH:       0.9,         // stroke width in logical px

  // Pulses
  MAX_PULSES:       14,          // max travelling pulses alive at once
  PULSE_HOPS:       [6, 10],     // [min, max] hops per walk
  PULSE_COLOR:      '#fde047',   // yellow core (white highlight added in draw)
  PULSE_SPEED:      [0.009, 0.018], // [min, max] t/ms advance per hop
  PULSE_RADIUS:     3.0,         // base radius
  PULSE_TRAIL:      6,           // trail dot count

  // Shield / rings
  SHIELD_X:         0.68,        // fractional x position in hero
  SHIELD_Y:         0.50,        // fractional y position in hero
  RING_INTERVAL:    6200,        // ms between attack-ring cycles (red in, green out)
  RING_SPEED:       0.38,        // logical px/ms ring expansion

  // Hover / spotlight
  HOVER_RADIUS:     170,         // px — nodes within this radius glow
  HOVER_DECAY:      0.08,        // intensity decay per frame (fraction)
  HOVER_GROW:       1.6,         // max radius multiplier at d=0
  SPOTLIGHT_ALPHA:  0.055,       // spotlight radial gradient peak alpha (0 = off)
  HOVER_TOUCH_DISABLE: true,     // disable hover effects on touch devices

  // Performance
  DPR_CAP:          1.5,         // cap device pixel ratio
  FRAME_BUDGET_MS:  22,          // avg frame time above this triggers quality reduction
  FRAME_SAMPLE:     30,          // frames to average for budget check
  REDUCE_FACTOR:    0.75,        // multiply node count by this when over budget
  NODE_MIN_AFTER:   40,          // floor after auto-reduce

  // Drift
  DRIFT_SPEED:      0.22,        // max velocity component (logical px/frame at 60fps)

  // Brightness dim inside text block
  TEXT_RECT_DIM:    0.45,        // 0–1; nodes/links inside headline rect draw at this alpha fraction
}
// ─────────────────────────────────────────────────────────────────────────────

// ── Colour helpers ────────────────────────────────────────────────────────────
function hslToRgb(h, s, l) {
  s /= 100; l /= 100
  const k = n => (n + h / 30) % 12
  const a = s * Math.min(l, 1 - l)
  const f = n => l - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)))
  return [Math.round(f(0) * 255), Math.round(f(8) * 255), Math.round(f(4) * 255)]
}

/** Build PALETTE_STEPS rgb tuples mapped 0..1 along the colour band */
function buildPalette(hueOffset = 0) {
  const steps = CONFIG.PALETTE_STEPS
  const anchors = CONFIG.BASE_HUES
  const pal = []
  for (let i = 0; i < steps; i++) {
    const t = i / (steps - 1)
    // interpolate through anchors cyclically
    const seg = t * (anchors.length - 1)
    const lo  = Math.floor(seg)
    const hi  = Math.min(lo + 1, anchors.length - 1)
    const frac = seg - lo
    const hue = ((anchors[lo] + (anchors[hi] - anchors[lo]) * frac + hueOffset) % 360 + 360) % 360
    pal.push(hslToRgb(hue, CONFIG.SATURATION, CONFIG.LIGHTNESS))
  }
  return pal
}

/** Map a 0..1 position to a palette index */
function palIdx(t) {
  return Math.round(t * (CONFIG.PALETTE_STEPS - 1)) % CONFIG.PALETTE_STEPS
}

/** Blend two [r,g,b] colours by t */
function blendRgb(c1, c2, t) {
  return [
    Math.round(c1[0] + (c2[0] - c1[0]) * t),
    Math.round(c1[1] + (c2[1] - c1[1]) * t),
    Math.round(c1[2] + (c2[2] - c1[2]) * t),
  ]
}

// ── Spatial grid ──────────────────────────────────────────────────────────────
function buildGrid(nodes, cellSize, W, H) {
  const cols = Math.ceil(W / cellSize)
  const rows = Math.ceil(H / cellSize)
  const grid = new Map()
  nodes.forEach((n, i) => {
    const cx = Math.floor(n.x / cellSize)
    const cy = Math.floor(n.y / cellSize)
    const key = cy * cols + cx
    if (!grid.has(key)) grid.set(key, [])
    grid.get(key).push(i)
  })
  return { grid, cols, rows, cellSize }
}

function nearbyPairs(nodes, cellSize, W, H) {
  const { grid, cols } = buildGrid(nodes, cellSize, W, H)
  const pairs = []
  const seen = new Set()
  nodes.forEach((n, i) => {
    const cx = Math.floor(n.x / cellSize)
    const cy = Math.floor(n.y / cellSize)
    for (let dy = -1; dy <= 1; dy++) {
      for (let dx = -1; dx <= 1; dx++) {
        const key = (cy + dy) * cols + (cx + dx)
        const bucket = grid.get(key)
        if (!bucket) continue
        for (const j of bucket) {
          if (j <= i) continue
          const id = i * 100000 + j
          if (seen.has(id)) continue
          seen.add(id)
          const ddx = nodes[i].x - nodes[j].x
          const ddy = nodes[i].y - nodes[j].y
          const d2 = ddx * ddx + ddy * ddy
          if (d2 < cellSize * cellSize * 4) pairs.push([i, j, Math.sqrt(d2)])
        }
      }
    }
  })
  return pairs
}

/** From pairs, build per-node adjacency respecting MAX_LINKS */
function buildAdjacency(nodes, pairs) {
  const dist = CONFIG.LINK_DIST
  const maxLinks = CONFIG.MAX_LINKS
  const adj = nodes.map(() => [])          // adj[i] = [{j, d}]
  const degree = new Int32Array(nodes.length)
  // sort by distance ascending
  pairs.sort((a, b) => a[2] - b[2])
  for (const [i, j, d] of pairs) {
    if (d >= dist) continue
    if (degree[i] >= maxLinks || degree[j] >= maxLinks) continue
    adj[i].push({ j, d })
    adj[j].push({ i: j, j: i, d })   // store both directions
    degree[i]++
    degree[j]++
  }
  return adj
}

// ── Glow sprites ─────────────────────────────────────────────────────────────
/** Pre-render one radial glow sprite for a palette colour.
 *  Returns an OffscreenCanvas (or regular canvas fallback). */
function makeSprite(rgb, radius) {
  const size = Math.ceil(radius * 4)
  let oc
  if (typeof OffscreenCanvas !== 'undefined') {
    oc = new OffscreenCanvas(size, size)
  } else {
    oc = document.createElement('canvas')
    oc.width = size; oc.height = size
  }
  const c = oc.getContext('2d')
  const cx = size / 2, cy = size / 2
  const grad = c.createRadialGradient(cx, cy, 0, cx, cy, size / 2)
  grad.addColorStop(0,   `rgba(${rgb[0]},${rgb[1]},${rgb[2]},0.9)`)
  grad.addColorStop(0.3, `rgba(${rgb[0]},${rgb[1]},${rgb[2]},0.45)`)
  grad.addColorStop(1,   `rgba(${rgb[0]},${rgb[1]},${rgb[2]},0)`)
  c.fillStyle = grad
  c.beginPath()
  c.arc(cx, cy, size / 2, 0, Math.PI * 2)
  c.fill()
  return oc
}

// ── Main component ────────────────────────────────────────────────────────────
export default function MeshNetwork() {
  const canvasRef = useRef(null)

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return

    // The hero section is the canvas's parent's parent (.hero)
    const heroEl = canvas.parentElement
    if (!heroEl) return

    const ctx = canvas.getContext('2d')
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    const isTouch  = window.matchMedia('(hover: none)').matches

    // ── State ──────────────────────────────────────────────────────────────
    let W = 0, H = 0, dpr = 1
    let nodes = []
    let adj   = []          // adjacency list rebuilt every GRID_REBUILD frames
    let frameCount  = 0
    let hueOffset   = 0     // drifts slowly over time
    let palette     = buildPalette(0)
    let sprites     = []    // sprites[palIdx] = OffscreenCanvas

    // rings: { r, alpha, color: [r,g,b] }
    let rings = []
    // pulses: { walk:[], hop, t, speed, trail:[{x,y,a}] }
    let pulses = []
    // next ring cycle
    let nextRingAt = 0

    // text block rect (logical px, updated on resize)
    let textRect = null   // { x, y, w, h }

    // hover
    let hoverX = 0, hoverY = 0, hoverActive = false
    const hoverIntensity = []  // per node, 0..1

    // perf
    const frameTimes = []
    let spotlightOff = false

    let running = true
    let rafId   = null
    let lastMs  = 0

    // ── Palette / sprites ──────────────────────────────────────────────────
    function rebuildPalette() {
      palette = buildPalette(hueOffset)
      const maxR = CONFIG.NODE_R_MAX
      sprites = palette.map(rgb => makeSprite(rgb, maxR * 2.5))
    }
    rebuildPalette()

    // ── Node colour ────────────────────────────────────────────────────────
    function nodeColor(n) {
      // Map position (x/W, y/H) to palette
      const t = (n.x / W + n.y / H) / 2
      return palIdx(t)
    }

    // ── Init nodes ─────────────────────────────────────────────────────────
    function computeNodeCount() {
      const area = W * H
      return Math.max(CONFIG.NODE_MIN, Math.min(CONFIG.NODE_MAX,
        Math.round(area / CONFIG.SQ_PER_NODE)))
    }

    function initNodes(count) {
      nodes = []
      for (let i = 0; i < count; i++) {
        const phase = Math.random() * Math.PI * 2
        nodes.push({
          x:  Math.random() * W,
          y:  Math.random() * H,
          vx: (Math.random() - 0.5) * CONFIG.DRIFT_SPEED * 2,
          vy: (Math.random() - 0.5) * CONFIG.DRIFT_SPEED * 2,
          r:  CONFIG.NODE_R_MIN + Math.random() * (CONFIG.NODE_R_MAX - CONFIG.NODE_R_MIN),
          phase,
        })
      }
      hoverIntensity.length = 0
      for (let i = 0; i < nodes.length; i++) hoverIntensity[i] = 0
      adj = []
    }

    // ── Measure text rect from DOM ──────────────────────────────────────────
    function measureTextRect() {
      // .hero-left is the first child of heroEl
      const heroLeft = heroEl.querySelector('.hero-left')
      if (!heroLeft) { textRect = null; return }
      const heroRect = heroEl.getBoundingClientRect()
      const lr = heroLeft.getBoundingClientRect()
      // Convert to canvas logical coordinates
      textRect = {
        x: lr.left - heroRect.left,
        y: lr.top  - heroRect.top,
        w: lr.width,
        h: lr.height,
      }
    }

    // Returns 1 if node is fully outside textRect, TEXT_RECT_DIM if inside
    function textDimFactor(n) {
      if (!textRect) return 1
      const pad = 10
      if (n.x > textRect.x - pad && n.x < textRect.x + textRect.w + pad &&
          n.y > textRect.y - pad && n.y < textRect.y + textRect.h + pad) {
        return CONFIG.TEXT_RECT_DIM
      }
      return 1
    }

    // ── Pulses ─────────────────────────────────────────────────────────────
    function trySpawnPulse() {
      if (pulses.length >= CONFIG.MAX_PULSES || nodes.length < 4) return
      // Build a random walk
      const hops = CONFIG.PULSE_HOPS[0] + Math.floor(Math.random() * (CONFIG.PULSE_HOPS[1] - CONFIG.PULSE_HOPS[0] + 1))
      const walk = []
      let cur = Math.floor(Math.random() * nodes.length)
      let prev = -1
      for (let h = 0; h < hops; h++) {
        const neighbours = (adj[cur] || []).map(e => e.j ?? e.i).filter(x => x !== cur)
        const opts = neighbours.filter(n => n !== prev)
        const pool = opts.length > 0 ? opts : neighbours
        if (pool.length === 0) break
        const next = pool[Math.floor(Math.random() * pool.length)]
        walk.push([cur, next])
        prev = cur
        cur  = next
      }
      if (walk.length === 0) return
      pulses.push({
        walk,
        hop: 0,
        t:   0,
        speed: CONFIG.PULSE_SPEED[0] + Math.random() * (CONFIG.PULSE_SPEED[1] - CONFIG.PULSE_SPEED[0]),
        trail: [],
      })
    }

    // ── Rings ──────────────────────────────────────────────────────────────
    function triggerRing(now) {
      // Red pulse in, then green out after a beat
      rings.push({ r: 4, alpha: 0.8, color: [239, 68, 68],  born: now })
      rings.push({ r: 4, alpha: 0.6, color: [52, 211, 153], born: now + 600 })
      nextRingAt = now + CONFIG.RING_INTERVAL
    }

    // ── Resize ─────────────────────────────────────────────────────────────
    let resizeTimer = null
    function doResize() {
      const rect = heroEl.getBoundingClientRect()
      dpr = Math.min(window.devicePixelRatio || 1, CONFIG.DPR_CAP)
      W   = rect.width  || 800
      H   = rect.height || 500
      canvas.width  = Math.round(W * dpr)
      canvas.height = Math.round(H * dpr)
      canvas.style.width  = `${W}px`
      canvas.style.height = `${H}px`
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      measureTextRect()
      const count = computeNodeCount()
      initNodes(count)
      rebuildPalette()
      frameCount = 0
      adj = []
    }

    function scheduleResize() {
      clearTimeout(resizeTimer)
      resizeTimer = setTimeout(doResize, 60)
    }

    const ro = new ResizeObserver(scheduleResize)
    ro.observe(heroEl)
    doResize()

    // ── Pointer tracking (passive, no React state) ─────────────────────────
    const onPointerMove = (e) => {
      if (isTouch) return
      const rect = heroEl.getBoundingClientRect()
      hoverX = e.clientX - rect.left
      hoverY = e.clientY - rect.top
      hoverActive = true
    }
    const onPointerLeave = () => { hoverActive = false }

    if (!isTouch && !reduced) {
      heroEl.addEventListener('pointermove', onPointerMove, { passive: true })
      heroEl.addEventListener('pointerleave', onPointerLeave, { passive: true })
    }

    // ── Perf check ─────────────────────────────────────────────────────────
    function checkPerf(dt) {
      frameTimes.push(dt)
      if (frameTimes.length < CONFIG.FRAME_SAMPLE) return
      const avg = frameTimes.reduce((s, v) => s + v, 0) / frameTimes.length
      frameTimes.length = 0
      if (avg > CONFIG.FRAME_BUDGET_MS) {
        const newCount = Math.max(CONFIG.NODE_MIN_AFTER, Math.round(nodes.length * CONFIG.REDUCE_FACTOR))
        if (newCount < nodes.length) {
          initNodes(newCount)
          adj = []
        }
        spotlightOff = true
      }
    }

    // ── Draw helpers ───────────────────────────────────────────────────────

    // Draw a glow sprite centred at (x,y) with radius r and alpha
    function drawGlowSprite(si, x, y, r, alpha) {
      const sp = sprites[si]
      if (!sp) return
      const size = sp.width  // square
      const scale = (r * 4) / size
      const drawW = size * scale
      const drawH = sp.height * scale
      ctx.globalAlpha = alpha
      ctx.globalCompositeOperation = 'lighter'
      ctx.drawImage(sp, x - drawW / 2, y - drawH / 2, drawW, drawH)
      ctx.globalCompositeOperation = 'source-over'
      ctx.globalAlpha = 1
    }

    function drawShield(cx, cy) {
      const s = 24
      ctx.save()
      ctx.translate(cx, cy)
      ctx.strokeStyle = `rgba(56,189,248,0.85)`
      ctx.lineWidth = 2
      ctx.lineJoin = 'round'
      ctx.beginPath()
      ctx.moveTo(0, -s)
      ctx.lineTo(s * 0.85, -s * 0.5)
      ctx.lineTo(s * 0.85, s * 0.1)
      ctx.quadraticCurveTo(s * 0.85, s * 0.65, 0, s)
      ctx.quadraticCurveTo(-s * 0.85, s * 0.65, -s * 0.85, s * 0.1)
      ctx.lineTo(-s * 0.85, -s * 0.5)
      ctx.closePath()
      ctx.stroke()
      // cloud icon inside
      ctx.strokeStyle = 'rgba(56,189,248,0.4)'
      ctx.lineWidth = 1
      ctx.beginPath()
      ctx.arc(-4, 2, 5, 0, Math.PI, false)
      ctx.arc(2,  2, 6, 0, Math.PI, false)
      ctx.arc(8,  4, 3, 0, Math.PI, false)
      ctx.stroke()
      ctx.restore()
    }

    // ── Main frame ─────────────────────────────────────────────────────────
    function frame(ms) {
      if (!running) return
      const dt = Math.min(ms - lastMs, 50)   // cap at 50ms to avoid spiral on tab resume
      lastMs = ms

      checkPerf(dt)

      // Drift hue offset slowly
      hueOffset = (hueOffset + dt * 0.004) % 360
      // Rebuild palette every ~3 s worth of hue drift (lazy, not every frame)
      if (frameCount % 90 === 0) rebuildPalette()

      // Rebuild adjacency every GRID_REBUILD frames
      frameCount++
      if (frameCount % CONFIG.GRID_REBUILD === 0 || adj.length === 0) {
        const pairs = nearbyPairs(nodes, CONFIG.LINK_DIST, W, H)
        adj = buildAdjacency(nodes, pairs)
      }

      ctx.clearRect(0, 0, W, H)

      // ── Move nodes ──
      for (const n of nodes) {
        n.x += n.vx
        n.y += n.vy
        if (n.x < -20) n.x = W + 20
        if (n.x > W + 20) n.x = -20
        if (n.y < -20) n.y = H + 20
        if (n.y > H + 20) n.y = -20
        n.phase += CONFIG.TWINKLE_SPEED * dt
      }

      const shX = W * CONFIG.SHIELD_X
      const shY = H * CONFIG.SHIELD_Y

      // ── Update hover intensities ──
      if (hoverActive && !isTouch) {
        const rSq = CONFIG.HOVER_RADIUS * CONFIG.HOVER_RADIUS
        for (let i = 0; i < nodes.length; i++) {
          const dx = nodes[i].x - hoverX
          const dy = nodes[i].y - hoverY
          const d2 = dx * dx + dy * dy
          if (d2 < rSq) {
            const t = 1 - Math.sqrt(d2) / CONFIG.HOVER_RADIUS
            hoverIntensity[i] = Math.min(1, (hoverIntensity[i] || 0) + t * 0.25)
          } else {
            hoverIntensity[i] = Math.max(0, (hoverIntensity[i] || 0) - CONFIG.HOVER_DECAY)
          }
        }
      } else {
        for (let i = 0; i < nodes.length; i++) {
          hoverIntensity[i] = Math.max(0, (hoverIntensity[i] || 0) - CONFIG.HOVER_DECAY)
        }
      }

      // ── Draw spotlight ──
      if (hoverActive && !spotlightOff && !isTouch && CONFIG.SPOTLIGHT_ALPHA > 0) {
        const sg = ctx.createRadialGradient(hoverX, hoverY, 0, hoverX, hoverY, CONFIG.HOVER_RADIUS * 1.4)
        sg.addColorStop(0,   `rgba(255,255,255,${CONFIG.SPOTLIGHT_ALPHA})`)
        sg.addColorStop(1,   'rgba(255,255,255,0)')
        ctx.fillStyle = sg
        ctx.beginPath()
        ctx.arc(hoverX, hoverY, CONFIG.HOVER_RADIUS * 1.4, 0, Math.PI * 2)
        ctx.fill()
      }

      // ── Draw links (batched by colour bucket) ──
      // Build bucket map: bucketKey → [{x1,y1,x2,y2,alpha}]
      const lineBuckets = new Map()
      for (let i = 0; i < nodes.length; i++) {
        const links = adj[i] || []
        for (const edge of links) {
          const j = edge.j ?? edge.i
          if (j <= i) continue    // avoid double draw
          const d  = edge.d
          const na = nodes[i], nb = nodes[j]
          const dimA = textDimFactor(na)
          const dimB = textDimFactor(nb)
          const dim  = (dimA + dimB) / 2
          const hov  = Math.max(hoverIntensity[i] || 0, hoverIntensity[j] || 0)
          const baseAlpha = CONFIG.LINK_ALPHA_FAR + (CONFIG.LINK_ALPHA_NEAR - CONFIG.LINK_ALPHA_FAR) * (1 - d / CONFIG.LINK_DIST)
          const alpha = (baseAlpha + hov * 0.3) * dim

          // bucket by blended palette colour
          const ci = nodeColor(na), cj = nodeColor(nb)
          const bk = ci * CONFIG.PALETTE_STEPS + cj
          if (!lineBuckets.has(bk)) lineBuckets.set(bk, { ci, cj, segs: [] })
          lineBuckets.get(bk).segs.push({ x1: na.x, y1: na.y, x2: nb.x, y2: nb.y, alpha })
        }
      }
      // Stroke each bucket
      for (const { ci, cj, segs } of lineBuckets.values()) {
        const col = blendRgb(palette[ci], palette[cj], 0.5)
        for (const seg of segs) {
          ctx.strokeStyle = `rgba(${col[0]},${col[1]},${col[2]},${seg.alpha.toFixed(2)})`
          ctx.lineWidth = CONFIG.LINK_WIDTH
          ctx.beginPath()
          ctx.moveTo(seg.x1, seg.y1)
          ctx.lineTo(seg.x2, seg.y2)
          ctx.stroke()
        }
      }

      // ── Draw nodes (glow sprites + solid fill) ──
      for (let i = 0; i < nodes.length; i++) {
        const n   = nodes[i]
        const si  = nodeColor(n)
        const twinkle = 0.75 + 0.25 * Math.sin(n.phase)
        const dim  = textDimFactor(n)
        const hov  = hoverIntensity[i] || 0
        const grow = 1 + hov * (CONFIG.HOVER_GROW - 1)
        const r    = n.r * grow

        // glow sprite via 'lighter' blend
        drawGlowSprite(si, n.x, n.y, r * 1.6, twinkle * 0.55 * dim + hov * 0.25)

        // solid core
        const col = palette[si]
        ctx.globalAlpha = (0.8 + hov * 0.2) * twinkle * dim
        ctx.fillStyle = `rgb(${col[0]},${col[1]},${col[2]})`
        ctx.beginPath()
        ctx.arc(n.x, n.y, r, 0, Math.PI * 2)
        ctx.fill()
        ctx.globalAlpha = 1
      }

      // ── Draw rings ──
      for (const ring of rings) {
        if (ms < ring.born) continue
        ring.r += CONFIG.RING_SPEED * dt
        ring.alpha = Math.max(0, 0.8 * (1 - ring.r / 160))
        if (ring.alpha <= 0) continue
        ctx.beginPath()
        ctx.arc(shX, shY, ring.r, 0, Math.PI * 2)
        ctx.strokeStyle = `rgba(${ring.color[0]},${ring.color[1]},${ring.color[2]},${ring.alpha.toFixed(2)})`
        ctx.lineWidth = 1.5
        ctx.stroke()
      }
      rings = rings.filter(r => r.alpha > 0)

      // ── Draw shield ──
      drawShield(shX, shY)

      // ── Update & draw pulses ──
      for (const p of pulses) {
        if (p.hop >= p.walk.length) continue
        p.t += p.speed * dt

        const [from, to] = p.walk[p.hop]
        const na = nodes[from], nb = nodes[to]
        if (!na || !nb) { p.hop++; p.t = 0; continue }

        if (p.t >= 1) {
          // advance to next hop
          p.hop++
          p.t = 0
          continue
        }

        const px = na.x + (nb.x - na.x) * p.t
        const py = na.y + (nb.y - na.y) * p.t

        // trail
        p.trail.push({ x: px, y: py, a: 1 })
        if (p.trail.length > CONFIG.PULSE_TRAIL) p.trail.shift()

        // draw trail
        for (let ti = 0; ti < p.trail.length; ti++) {
          const tr = p.trail[ti]
          const ta = tr.a * (ti / p.trail.length) * 0.5
          if (ta < 0.02) continue
          ctx.beginPath()
          ctx.arc(tr.x, tr.y, CONFIG.PULSE_RADIUS * 0.5, 0, Math.PI * 2)
          ctx.fillStyle = `rgba(253,224,71,${ta.toFixed(2)})`
          ctx.fill()
          tr.a *= 0.82
        }

        // bright head
        ctx.beginPath()
        ctx.arc(px, py, CONFIG.PULSE_RADIUS, 0, Math.PI * 2)
        ctx.fillStyle = CONFIG.PULSE_COLOR
        ctx.fill()
        // white hot core
        ctx.beginPath()
        ctx.arc(px, py, CONFIG.PULSE_RADIUS * 0.5, 0, Math.PI * 2)
        ctx.fillStyle = 'rgba(255,255,255,0.9)'
        ctx.fill()
      }
      pulses = pulses.filter(p => p.hop < p.walk.length)

      // ── Spawn pulses ──
      if (ms > 2000 && frameCount % 18 === 0) trySpawnPulse()

      // ── Trigger ring cycle ──
      if (ms > 1000 && ms >= nextRingAt) triggerRing(ms)

      if (!reduced) rafId = requestAnimationFrame(frame)
    }

    // ── Pause on hidden / off-screen ───────────────────────────────────────
    const onVis = () => {
      if (!document.hidden && !reduced) {
        if (!running) {
          running = true
          lastMs = performance.now()
          rafId = requestAnimationFrame(frame)
        }
      } else {
        running = false
        if (rafId) { cancelAnimationFrame(rafId); rafId = null }
      }
    }
    document.addEventListener('visibilitychange', onVis)

    const io = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting && !reduced) {
        if (!running) {
          running = true
          lastMs = performance.now()
          rafId = requestAnimationFrame(frame)
        }
      } else {
        running = false
        if (rafId) { cancelAnimationFrame(rafId); rafId = null }
      }
    }, { threshold: 0.05 })
    io.observe(heroEl)

    // ── Start ──────────────────────────────────────────────────────────────
    if (reduced) {
      // One static frame, no animation
      frame(0)
      running = false
    } else if (!document.hidden) {
      lastMs = performance.now()
      rafId = requestAnimationFrame(frame)
    }

    // ── Cleanup ────────────────────────────────────────────────────────────
    return () => {
      running = false
      if (rafId) cancelAnimationFrame(rafId)
      ro.disconnect()
      io.disconnect()
      clearTimeout(resizeTimer)
      document.removeEventListener('visibilitychange', onVis)
      if (!isTouch && !reduced) {
        heroEl.removeEventListener('pointermove', onPointerMove)
        heroEl.removeEventListener('pointerleave', onPointerLeave)
      }
    }
  }, [])   // no deps — all state is inside the effect

  return (
    <canvas
      ref={canvasRef}
      className="hero-mesh-canvas"
      aria-hidden="true"
    />
  )
}
