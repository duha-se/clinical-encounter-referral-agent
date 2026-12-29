import { Check, Search } from 'lucide-react'
import { useEffect, useId, useState, type KeyboardEvent } from 'react'
import { ApiFailure, type ApiClient } from '../../api/client'
import type { CatalogService, SearchResult } from '../../api/types'
import { Card } from '../../components/ui/Card'
import { useI18n } from '../../i18n/I18nProvider'
import { ServiceNamesView, ServiceSummary } from './ServiceBits'
import { nameIn } from './serviceView'

export const MIN_CHARS = 2
export const DEBOUNCE_MS = 300

type State =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'done'; result: SearchResult }
  | { status: 'error'; code: string }

/**
 * Search of the real services catalog through GET /api/services/search, with suggestions in a dropdown while typing.
 * Nothing is listed here that the server did not return, and nothing is preselected: a service is chosen only by a
 * click, or by the arrow keys and Enter. 300 ms debounce, at least 2 characters.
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
  const { t, lang } = useI18n()
  const [query, setQuery] = useState('')
  const [state, setState] = useState<State>({ status: 'idle' })
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(-1)
  const inputId = useId()
  const hintId = useId()
  const listId = useId()

  useEffect(() => {
    const q = query.trim()
    setActive(-1)
    if (q.length < MIN_CHARS) {
      setState({ status: 'idle' })
      return
    }
    const controller = new AbortController()
    const timer = setTimeout(() => {
      setState({ status: 'loading' })
      client.searchServices(q, controller.signal).then(
        (result) => {
          setActive(-1) // a new list: the old position would point at another service
          setState({ status: 'done', result })
        },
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
  const expanded = open && found.length > 0
  const optionId = (index: number) => `${listId}-${index}`

  useEffect(() => {
    if (active >= 0) document.getElementById(optionId(active))?.scrollIntoView?.({ block: 'nearest' })
  }, [active])

  const choose = (service: CatalogService) => {
    setOpen(false)
    setActive(-1)
    onChoose(service)
  }

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.nativeEvent.isComposing) return
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      if (found.length === 0) return
      e.preventDefault()
      const step = e.key === 'ArrowDown' ? 1 : -1
      setOpen(true)
      setActive(expanded && active >= 0 ? (active + step + found.length) % found.length : step === 1 ? 0 : found.length - 1)
    } else if (e.key === 'Enter' && expanded && active >= 0) {
      e.preventDefault()
      choose(found[active]!)
    } else if (e.key === 'Escape' && expanded) {
      e.preventDefault() // closes the list only; the typed text stays
      setOpen(false)
      setActive(-1)
    }
  }

  return (
    <Card aria-labelledby="search-title" className="space-y-3">
      <h2 id="search-title" className="text-xl font-bold">{t('rfSearchTitle')}</h2>
      <label htmlFor={inputId} className="block font-semibold">{t('rfSearchLabel')}</label>
      <div className="relative">
        <Search aria-hidden className="pointer-events-none absolute inset-s-3 top-1/2 size-5 -translate-y-1/2 text-muted" />
        <input
          id={inputId}
          type="search"
          role="combobox"
          aria-expanded={expanded}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={expanded && active >= 0 ? optionId(active) : undefined}
          dir="auto"
          autoComplete="off"
          maxLength={80}
          aria-describedby={hintId}
          value={query}
          onChange={(e) => {
            setQuery(e.target.value)
            setOpen(true)
            setActive(-1)
          }}
          onKeyDown={onKeyDown}
          onFocus={() => setOpen(true)}
          onBlur={() => setOpen(false)}
          className="block min-h-11 w-full rounded-lg border border-muted bg-white ps-10 pe-3"
        />
        <ul
          id={listId}
          role="listbox"
          aria-label={t('rfSearchTitle')}
          hidden={!expanded}
          className="absolute inset-x-0 top-full z-20 mt-1 max-h-96 overflow-y-auto rounded-xl border border-muted bg-white shadow-lg"
        >
          {expanded &&
            found.map((service, index) => (
              <li
                key={service.service_id}
                id={optionId(index)}
                role="option"
                aria-selected={index === active}
                aria-label={nameIn(service.name, lang)}
                onMouseDown={(e) => e.preventDefault()} // keep the focus in the input until the click
                onClick={() => choose(service)}
                className={`cursor-pointer space-y-2 border-b border-oat p-3 last:border-b-0 hover:bg-oat/60 ${index === active ? 'bg-oat' : ''}`}
              >
                <span className="flex items-start justify-between gap-2">
                  <ServiceNamesView names={service.name} arSource={service.name_ar_source} />
                  {service.service_id === chosenId && <Check aria-label={t('rfChosen')} className="size-5 shrink-0 text-olive" />}
                </span>
                {service.matched_parts && (
                  <span dir="auto" className="block text-sm">
                    {service.matched_parts.map(([text, hit], i) =>
                      hit ? <mark key={i} className="rounded bg-amber-soft font-bold text-amber-ink">{text}</mark> : <span key={i}>{text}</span>,
                    )}
                  </span>
                )}
                <ServiceSummary service={service} />
              </li>
            ))}
        </ul>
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
        {result && result.excluded.length > 0 && (
          <ul className="space-y-2">
            {result.excluded.map((e) => (
              <li key={e.service_id} className="rounded-xl border border-dashed border-amber-line p-3">
                {e.name && <ServiceNamesView names={e.name} arSource={e.name_ar_source} />}
                <p className="text-sm text-amber-ink">{t('rfNeedsReview')}</p>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Card>
  )
}
