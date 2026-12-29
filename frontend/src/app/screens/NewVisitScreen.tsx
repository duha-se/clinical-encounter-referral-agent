import { useEffect, useRef, useState } from 'react'
import { api, ApiError } from '../api/client'
import type { VisitAnswer } from '../api/types'
import { useText } from '../text'
import { Alert, Spinner } from '../ui'

/** "New visit": a new encounter, without registering or choosing a patient. The server reuses an untouched one of
 * this doctor, so opening this page again leaves no empty visits behind. The browser then shows that encounter's
 * recording step (#/visits/<id>), so a reload or Back keeps it. */
export function NewVisitScreen() {
  const { t, lang, errorText } = useText()
  const [error, setError] = useState('')
  const once = useRef(false)  // StrictMode runs effects twice in development: create only once
  useEffect(() => {
    if (once.current) return
    once.current = true
    api<VisitAnswer>('POST', '/visits', { language: lang })
      .then((r) => window.location.replace(`#/visits/${r.visit.id}`))
      .catch((e) => setError(errorText(e instanceof ApiError ? e.code : 'generic')))
  }, [lang, errorText])
  return error ? <Alert tone="error">{error}</Alert> : <Spinner label={t('loading')} />
}
