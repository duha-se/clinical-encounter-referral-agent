import { Play } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { api, ApiError } from '../api/client'
import type { Patient, VisitAnswer, VisitSummary } from '../api/types'
import { go } from '../router'
import { PageTitle } from '../shell'
import { useText } from '../text'
import { Alert, dateTime, Spinner } from '../ui'
import { PhaseBadge } from './phase'

export function PatientScreen({ id }: { id: string }) {
  const { t, locale, errorText } = useText()
  const [data, setData] = useState<{ patient: Patient; visits: VisitSummary[] } | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    api<{ patient: Patient; visits: VisitSummary[] }>('GET', `/patients/${id}`).then(setData)
      .catch((e) => setError(errorText(e instanceof ApiError ? e.code : 'generic')))
  }, [id, errorText])

  const start = async () => {
    setBusy(true)
    try {
      const r = await api<VisitAnswer>('POST', '/visits', { patient_id: id, language: data?.patient.language ?? 'auto' })
      go({ name: 'visit', id: r.visit.id })
    } catch (e) {
      setError(errorText(e instanceof ApiError ? e.code : 'generic'))
      setBusy(false)
    }
  }

  if (error) return <Alert tone="error">{error}</Alert>
  if (!data) return <Spinner label={t('loading')} />
  const p = data.patient
  const sex = p.sex ? t(p.sex === 'female' ? 'sexFemale' : p.sex === 'male' ? 'sexMale' : 'sexOther') : t('notStated')
  return (
    <>
      <PageTitle title={p.full_name}>
        <Button variant="approve" onClick={start} disabled={busy} data-testid="start-visit"><Play aria-hidden className="size-5 rtl:-scale-x-100" />{t('startVisit')}</Button>
      </PageTitle>
      <Card>
        <dl className="grid gap-3 sm:grid-cols-4">
          <div><dt className="text-sm text-muted">{t('fileNumber')}</dt><dd className="font-semibold"><bdi dir="ltr">{p.file_number}</bdi></dd></div>
          <div><dt className="text-sm text-muted">{t('birthYear')}</dt><dd className="font-semibold">{p.birth_year ?? t('notStated')}</dd></div>
          <div><dt className="text-sm text-muted">{t('sex')}</dt><dd className="font-semibold">{sex}</dd></div>
          <div><dt className="text-sm text-muted">{t('preferredLanguage')}</dt><dd className="font-semibold">{t(p.language === 'ar' ? 'langAr' : p.language === 'he' ? 'langHe' : 'langEn')}</dd></div>
        </dl>
      </Card>
      <Card aria-labelledby="history">
        <h2 id="history" className="mb-3 text-xl font-bold">{t('visitHistory')}</h2>
        {data.visits.length === 0 ? <p className="py-4 text-muted">{t('noVisits')}</p> : (
          <ul className="divide-y divide-oat rounded-xl border border-oat">
            {data.visits.map((v) => (
              <li key={v.id}>
                <button type="button" onClick={() => go({ name: 'visit', id: v.id })} className="flex w-full flex-wrap items-center justify-between gap-2 p-3 text-start hover:bg-ivory">
                  <span className="font-semibold">{dateTime(locale, v.created_at)}</span>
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
