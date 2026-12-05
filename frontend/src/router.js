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
