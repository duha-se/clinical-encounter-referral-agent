import { useEffect, useState } from 'react'

/** Hash routes, so reload and Back work without a router dependency and without server routes. Links from emails
 * carry their one-time token in the hash: it never reaches a server log or a Referer header. */
export type Route =
  | { name: 'patients'; google?: string }
  | { name: 'patient'; id: string }
  | { name: 'visits' }
  | { name: 'visit'; id: string }
  | { name: 'audit'; visit?: string }
  | { name: 'account'; google?: string }
  | { name: 'signin'; google?: string }
  | { name: 'register' }
  | { name: 'forgot' }
  | { name: 'verify'; token: string }
  | { name: 'reset'; token: string }

const ID = /^[a-z]{2,3}_[0-9a-f]{16}$/
const TOKEN = /^[A-Za-z0-9_-]{32,64}$/
const CODE = /^[a-z_]{2,40}$/

export function parse(hash: string): Route {
  const [path, query = ''] = hash.replace(/^#\/?/, '').split('?')
  const [a, b] = path.split('/')
  const g = new URLSearchParams(query).get('google') ?? undefined
  const google = g && CODE.test(g) ? g : undefined
  if (a === 'patients' && b && ID.test(b)) return { name: 'patient', id: b }
  if (a === 'visits' && b && ID.test(b)) return { name: 'visit', id: b }
  if (a === 'visits') return { name: 'visits' }
  if (a === 'audit') return { name: 'audit', visit: b && ID.test(b) ? b : undefined }
  if (a === 'account') return { name: 'account', google }
  if (a === 'signin') return { name: 'signin', google }
  if (a === 'register') return { name: 'register' }
  if (a === 'forgot') return { name: 'forgot' }
  if (a === 'verify' && b && TOKEN.test(b)) return { name: 'verify', token: b }
  if (a === 'reset' && b && TOKEN.test(b)) return { name: 'reset', token: b }
  return { name: 'patients', google }
}

export function href(r: Route): string {
  switch (r.name) {
    case 'patient': return `#/patients/${r.id}`
    case 'visit': return `#/visits/${r.id}`
    case 'visits': return '#/visits'
    case 'audit': return r.visit ? `#/audit/${r.visit}` : '#/audit'
    case 'account': return '#/account'
    case 'signin': return '#/signin'
    case 'register': return '#/register'
    case 'forgot': return '#/forgot'
    case 'verify': case 'reset': return '#/signin'
    default: return '#/patients'
  }
}

export function go(r: Route) {
  const target = href(r)
  if (window.location.hash === target) window.dispatchEvent(new HashChangeEvent('hashchange'))
  else window.location.hash = target
  document.getElementById('main')?.focus()
}

/** Take a one-time token or a result code out of the address bar and the history, without changing the screen. */
export function scrub(r: Route) {
  window.history.replaceState(null, '', href(r))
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
