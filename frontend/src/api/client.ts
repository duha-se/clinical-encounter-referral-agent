import type {
  AuditEvent,
  CatalogService,
  ChainStatus,
  DemoAudio,
  Encounter,
  SearchResult,
  StepResponse,
  Suggestions,
} from './types'

/** A refused request. ``code`` and ``reasons`` are the server's static codes, never patient text. */
export class ApiFailure extends Error {
  readonly status: number
  readonly code: string
  readonly reasons: string[]
  constructor(status: number, code: string, reasons: string[] = []) {
    super(code)
    this.name = 'ApiFailure'
    this.status = status
    this.code = code
    this.reasons = reasons
  }
}

export interface ApiClient {
  demoAudio(): Promise<DemoAudio[]>
  startVisit(body: { audio_id: string; consent: boolean; recorded_by: string }): Promise<{ ok: true; encounter: Encounter }>
  correctSegment(id: string, segmentId: number, text: string, decidedBy: string): Promise<StepResponse>
  draftNote(id: string): Promise<StepResponse>
  editStatement(id: string, statementId: number, text: string, decidedBy: string): Promise<StepResponse>
  reviewSuggestion(id: string, statementId: number, decision: 'accepted' | 'rejected', decidedBy: string): Promise<StepResponse>
  decideNote(id: string, decision: 'approved' | 'rejected', decidedBy: string): Promise<StepResponse>
  suggestions(id: string): Promise<Suggestions>
  searchServices(query: string, signal?: AbortSignal): Promise<SearchResult>
  service(serviceId: string): Promise<CatalogService>
  createReferral(id: string, body: { service_id: string; needs_form17: boolean; decided_by: string }): Promise<StepResponse>
  complete(id: string, decidedBy: string): Promise<StepResponse>
  audit(id: string): Promise<{ events: AuditEvent[] }>
  verifyAudit(): Promise<ChainStatus>
}

export interface ClientOptions {
  baseUrl?: string
  token?: string
  fetchFn?: typeof fetch
}

const enc = encodeURIComponent

export function createClient({ baseUrl = 'http://127.0.0.1:8000', token, fetchFn }: ClientOptions = {}): ApiClient {
  const root = baseUrl.replace(/\/+$/, '')

  async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    if (token) headers['X-Rafiq-Token'] = token
    let response: Response
    try {
      response = await (fetchFn ?? fetch)(`${root}/api${path}`, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal,
      })
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') throw error
      throw new ApiFailure(0, 'network_error')
    }
    let data: unknown = null
    try {
      data = await response.json()
    } catch {
      /* an empty or non-JSON body is handled below */
    }
    if (!response.ok) {
      const e = (data ?? {}) as { error?: unknown; reasons?: unknown }
      const reasons = Array.isArray(e.reasons) ? e.reasons.filter((r): r is string => typeof r === 'string') : []
      throw new ApiFailure(response.status, typeof e.error === 'string' ? e.error : 'http_error', reasons)
    }
    return data as T
  }

  const v = (id: string) => `/visits/${enc(id)}`
  return {
    demoAudio: () => request('GET', '/demo-audio'),
    startVisit: (body) => request('POST', '/visits', body),
    correctSegment: (id, segmentId, text, decided_by) =>
      request('PATCH', `${v(id)}/segments/${segmentId}`, { text, decided_by }),
    draftNote: (id) => request('POST', `${v(id)}/note/draft`),
    editStatement: (id, statementId, text, decided_by) =>
      request('PATCH', `${v(id)}/note/statements/${statementId}`, { text, decided_by }),
    reviewSuggestion: (id, statementId, decision, decided_by) =>
      request('POST', `${v(id)}/note/statements/${statementId}/review`, { decision, decided_by }),
    decideNote: (id, decision, decided_by) => request('POST', `${v(id)}/note/decision`, { decision, decided_by }),
    suggestions: (id) => request('GET', `${v(id)}/referral/suggestions`),
    searchServices: (query, signal) => request('GET', `/services/search?q=${enc(query)}`, undefined, signal),
    service: (serviceId) => request('GET', `/services/${enc(serviceId)}`),
    createReferral: (id, body) => request('POST', `${v(id)}/referral`, body),
    complete: (id, decided_by) => request('POST', `${v(id)}/complete`, { decided_by }),
    audit: (id) => request('GET', `${v(id)}/audit`),
    verifyAudit: () => request('GET', '/audit/verify'),
  }
}

export function clientFromEnv(): ApiClient {
  return createClient({
    baseUrl: import.meta.env.VITE_API_URL || undefined,
    token: import.meta.env.VITE_API_TOKEN || undefined,
  })
}
