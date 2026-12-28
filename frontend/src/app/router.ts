import { useEffect, useState } from 'react'

/** Hash routes, so reload and Back work without a router dependency and without server routes. */
export type Route =
  | { name: 'patients' }
  | { name: 'patient'; id: string }
  | { name: 'visits' }
  | { name: 'visit'; id: string }
  | { name: 'audit'; visit?: string }

const ID = /^[a-z]{2,3}_[0-9a-f]{16}$/

export function parse(hash: string): Route {
  const [a, b] = hash.replace(/^#\/?/, '').split('/')
  if (a === 'patients' && b && ID.test(b)) return { name: 'patient', id: b }
  if (a === 'visits' && b && ID.test(b)) return { name: 'visit', id: b }
  if (a === 'visits') return { name: 'visits' }
  if (a === 'audit') return { name: 'audit', visit: b && ID.test(b) ? b : undefined }
  return { name: 'patients' }
}

export function href(r: Route): string {
  switch (r.name) {
    case 'patient': return `#/patients/${r.id}`
    case 'visit': return `#/visits/${r.id}`
    case 'visits': return '#/visits'
    case 'audit': return r.visit ? `#/audit/${r.visit}` : '#/audit'
    default: return '#/patients'
  }
}

export function go(r: Route) {
  window.location.hash = href(r)
  document.getElementById('main')?.focus()
}

export function useRoute(): Route {
  const [route, setRoute] = useState(() => parse(window.location.hash))
  useEffect(() => {
    const sync = () => setRoute(parse(window.location.hash))
    window.addEventListener('hashchange', sync)
    return () => window.removeEventListener('hashchange', sync)
  }, [])
  return route
}
