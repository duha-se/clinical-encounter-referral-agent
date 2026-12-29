import { Search } from 'lucide-react'
import { useEffect, useId, useState } from 'react'
import { ApiFailure, type ApiClient } from '../../api/client'
import type { CatalogService, SearchResult } from '../../api/types'
import { Card } from '../../components/ui/Card'
import { useI18n } from '../../i18n/I18nProvider'
import { ServiceNamesView, ServiceCard } from './ServiceBits'

export const MIN_CHARS = 2
export const DEBOUNCE_MS = 300

type State =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'done'; result: SearchResult }
  | { status: 'error'; code: string }

/**
 * Search of the real services catalog through GET /api/services/search. Nothing is listed here that the server did
 * not return. Names in any of the three languages, or a code. 300 ms debounce, at least 2 characters.
 */
export function ServiceSearch({
  client,
  chosenId,
  onChoose,
}: {
  client: ApiClient
  chosenId: string | null
  onChoose: (service: CatalogService) => void
}) {
  const { t } = useI18n()
  const [query, setQuery] = useState('')
  const [state, setState] = useState<State>({ status: 'idle' })
  const inputId = useId()
  const hintId = useId()

  useEffect(() => {
    const q = query.trim()
    if (q.length < MIN_CHARS) {
      setState({ status: 'idle' })
      return
    }
    const controller = new AbortController()
    const timer = setTimeout(() => {
      setState({ status: 'loading' })
      client.searchServices(q, controller.signal).then(
        (result) => setState({ status: 'done', result }),
        (error) => {
          if (controller.signal.aborted) return // a newer query replaced this one
          setState({ status: 'error', code: error instanceof ApiFailure ? error.code : 'unexpected_error' })
        },
      )
    }, DEBOUNCE_MS)
    return () => {
      clearTimeout(timer)
      controller.abort()
    }
  }, [query, client])

  const result = state.status === 'done' ? state.result : null
  const found = result ? [...result.matches, ...result.candidates] : []

  return (
    <Card aria-labelledby="search-title" className="space-y-3">
      <h2 id="search-title" className="text-xl font-bold">{t('rfSearchTitle')}</h2>
      <label htmlFor={inputId} className="block font-semibold">{t('rfSearchLabel')}</label>
      <div className="relative">
        <Search aria-hidden className="pointer-events-none absolute inset-s-3 top-1/2 size-5 -translate-y-1/2 text-muted" />
        <input
          id={inputId}
          type="search"
          dir="auto"
          autoComplete="off"
          maxLength={80}
          aria-describedby={hintId}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          className="block min-h-11 w-full rounded-lg border border-muted bg-white ps-10 pe-3"
        />
      </div>
      <p id={hintId} className="text-sm text-muted">{t('rfSearchHint')}</p>

      <div aria-live="polite" className="space-y-3">
        {state.status === 'loading' && <p role="status">{t('rfSearching')}</p>}
        {state.status === 'error' && (
          <p role="alert" className="rounded-lg border border-amber-line bg-amber-soft p-3 text-amber-ink">
            {t('errorCode')}: <bdi dir="ltr"><code>{state.code}</code></bdi>
          </p>
        )}
        {result && found.length === 0 && result.excluded.length === 0 && <p>{t('rfNoResults')}</p>}
        {found.length > 0 && (
          <ul className="space-y-2" aria-label={t('rfSearchTitle')}>
            {found.map((service) => (
              <ServiceCard key={service.service_id} service={service} chosen={service.service_id === chosenId} onChoose={onChoose} />
            ))}
          </ul>
        )}
        {result && result.excluded.length > 0 && (
          <ul className="space-y-2">
            {result.excluded.map((e) => (
              <li key={e.service_id} className="rounded-xl border border-dashed border-amber-line p-3">
                {e.name && <ServiceNamesView names={e.name} />}
                <p className="text-sm text-amber-ink">{t('rfNeedsReview')}</p>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Card>
  )
}
