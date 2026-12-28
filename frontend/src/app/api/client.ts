/** The only way the app talks to the backend. Same origin; the session is an HttpOnly cookie the page can not read. */
import type { Lang } from '../../i18n/translations'

let csrf = ''
let lang: Lang = 'ar'
export const setCsrf = (token: string) => { csrf = token }
export const setApiLang = (l: Lang) => { lang = l }

export class ApiError extends Error {
  constructor(public status: number, public code: string, public params: Record<string, string> = {}) {
    super(code)
  }
}

let onSignedOut: (() => void) | null = null
export const whenSignedOut = (fn: () => void) => { onSignedOut = fn }

export async function api<T = any>(method: string, path: string, body?: unknown, raw?: { data: Blob; name?: string }): Promise<T> {
  const headers: Record<string, string> = { 'X-Rafiq-Lang': lang }
  if (method !== 'GET') headers['X-Rafiq-CSRF'] = csrf || '-'  // before sign-in: the header alone (forces a CORS preflight)
  let payload: BodyInit | undefined
  if (raw) {
    payload = raw.data
    headers['Content-Type'] = 'application/octet-stream'
    if (raw.name) headers['X-File-Name'] = encodeURIComponent(raw.name).slice(0, 120)
  } else if (body !== undefined) {
    payload = JSON.stringify(body)
    headers['Content-Type'] = 'application/json'
  }
  let response: Response
  try {
    response = await fetch(`/api${path}`, { method, headers, body: payload, credentials: 'same-origin' })
  } catch {
    throw new ApiError(0, 'network')
  }
  const data = response.headers.get('content-type')?.includes('json') ? await response.json() : null
  if (!response.ok) {
    if (response.status === 401 && onSignedOut) onSignedOut()
    throw new ApiError(response.status, data?.error ?? 'server_error', data?.params ?? {})
  }
  return data as T
}
