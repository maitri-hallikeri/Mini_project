// Minimal hash router: "#/" = landing, "#/dashboard" = dashboard.

export function getRoute() {
  const h = window.location.hash
  if (h === '' || h === '#' || h === '#/') return 'landing'
  if (h.startsWith('#/dashboard')) return 'dashboard'
  // Any other "#/report/<id>" style hash — leave alone, return as-is.
  if (h.startsWith('#/report/')) return 'report'
  return 'landing'
}

export function navigate(hash) {
  window.location.hash = hash
}

export function onRouteChange(callback) {
  window.addEventListener('hashchange', callback)
  return () => window.removeEventListener('hashchange', callback)
}

/**
 * Smooth route transition.  Uses the View Transition API when available,
 * otherwise plays a CSS wipe overlay for ~450 ms before switching the hash.
 * Disabled (instant) under prefers-reduced-motion.
 */
export function goTo(hash) {
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  if (reduced) {
    navigate(hash)
    return
  }

  if (typeof document.startViewTransition === 'function') {
    document.startViewTransition(() => {
      navigate(hash)
    })
    return
  }

  // Fallback: scale+fade the page, run an accent wipe, then switch.
  const body = document.body
  const wipe = document.createElement('div')
  wipe.className = 'route-wipe'
  body.appendChild(wipe)

  body.classList.add('page-exiting')

  // Let the exit animation start, then trigger the wipe overlay.
  requestAnimationFrame(() => {
    wipe.classList.add('wipe-active')
  })

  setTimeout(() => {
    navigate(hash)
    body.classList.remove('page-exiting')
    setTimeout(() => {
      wipe.classList.remove('wipe-active')
      setTimeout(() => wipe.remove(), 200)
    }, 60)
  }, 450)
}
