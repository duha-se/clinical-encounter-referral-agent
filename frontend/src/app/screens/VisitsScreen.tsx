import { useEffect, useState } from 'react'
import { Card } from '../../components/ui/Card'
import { api, ApiError } from '../api/client'
import type { VisitSummary } from '../api/types'
import { go } from '../router'
import { PageTitle } from '../shell'
import { useText } from '../text'
import { Alert, dateTime, Spinner } from '../ui'
import { PhaseBadge } from './phase'

export function VisitsScreen() {
  const { t, locale, errorText } = useText()
  const [visits, setVisits] = useState<VisitSummary[] | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    api<{ visits: VisitSummary[] }>('GET', '/visits').then((r) => setVisits(r.visits))
      .catch((e) => setError(errorText(e instanceof ApiError ? e.code : 'generic')))
  }, [errorText])
  return (
    <>
      <PageTitle title={t('recentVisits')} note={t('visitsNote')} />
      <Card>
        {error ? <Alert tone="error">{error}</Alert> : visits === null ? <Spinner label={t('loading')} /> : visits.length === 0 ? (
          <p className="py-6 text-center text-muted">{t('noVisits')}</p>
        ) : (
          <ul className="divide-y divide-oat rounded-xl border border-oat">
            {visits.map((v) => (
              <li key={v.id}>
                <button type="button" onClick={() => go({ name: 'visit', id: v.id })} className="flex w-full flex-wrap items-center justify-between gap-2 p-3 text-start hover:bg-ivory">
                  <span>
                    <span dir="auto" className="block font-semibold">{v.patient_name}</span>
                    <span className="text-sm text-muted">{dateTime(locale, v.updated_at)} · <bdi dir="ltr">{v.file_number}</bdi></span>
                  </span>
                  <PhaseBadge phase={v.phase} />
                </button>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </>
  )
}
