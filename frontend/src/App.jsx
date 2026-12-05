import { useState, useEffect } from 'react'
import { getRoute, onRouteChange } from './router.js'
import Dashboard from './Dashboard.jsx'
import Landing from './Landing.jsx'

export default function App() {
  const [route, setRoute] = useState(getRoute)

  useEffect(() => {
    const off = onRouteChange(() => setRoute(getRoute()))
    return off
  }, [])

  if (route === 'dashboard') return <Dashboard />
  if (route === 'report') return <Dashboard />
  return <Landing />
}
