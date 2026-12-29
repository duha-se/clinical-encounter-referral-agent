import { ArrowLeft, ArrowRight, Play, TriangleAlert, VolumeX } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { ConsultationArt } from '../../components/shell/ConsultationArt'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { PageHeader } from '../../components/ui/PageHeader'
import { useI18n } from '../../i18n/I18nProvider'
import { useNavigation } from '../../navigation/Navigation'
import { useVisit } from './visit'

export function NewVisitScreen() {
  const { t, lang } = useI18n()
  const { navigate } = useNavigation()
  const visit = useVisit()
  const [audioId, setAudioId] = useState('')
  const chosen = audioId || visit.audioOptions[0]?.id || ''
  const [consent, setConsent] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const hasWork = visit.hasWork
  const NextIcon = lang === 'en' ? ArrowRight : ArrowLeft

  const start = async () => {
    setConfirming(false)
    if (await visit.startVisit(chosen || undefined)) navigate('transcript')
  }
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!consent) return
    if (hasWork) setConfirming(true)
    else start()
  }

  return (
    <>
      <PageHeader title={t('newVisitTitle')} note={t(visit.mode === 'api' ? 'apiNotice' : 'syntheticNotice')}>
        <ConsultationArt className="hidden w-56 shrink-0 sm:block xl:w-60" />
      </PageHeader>
      <Card className="max-w-2xl">
        <form onSubmit={submit} className="space-y-4">
          <div className="flex flex-wrap gap-2">
            <Badge>{t('demoVisit')}</Badge>
            <Badge>
              {t('doctorId')}: <bdi dir="ltr">{visit.doctorId}</bdi>
            </Badge>
          </div>
          <label className="block font-semibold">
            {t(visit.mode === 'api' ? 'chooseAudio' : 'sampleVisit')}
            <select
              value={chosen}
              onChange={(e) => setAudioId(e.target.value)}
              className="mt-1 block min-h-11 w-full rounded-lg border border-muted bg-white px-3 font-normal"
            >
              {visit.mode === 'api' ? (
                visit.audioOptions.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)
              ) : (
                <option>{t('sampleKnee')}</option>
              )}
            </select>
          </label>
          <p className="flex items-center gap-2 rounded-lg bg-ivory p-3 text-sm">
            <VolumeX aria-hidden className="size-5 shrink-0" />
            {t('noAudio')}
          </p>
          <label className="flex min-h-11 items-start gap-3 rounded-lg border border-oat p-3">
            <input
              type="checkbox"
              checked={consent}
              onChange={(e) => {
                setConsent(e.target.checked)
                setConfirming(false)
              }}
              className="mt-1 size-5 shrink-0 accent-olive"
            />
            {t('consentLabel')}
          </label>
          {confirming ? (
            <div role="alert" className="space-y-3 rounded-xl border border-amber-line bg-amber-soft p-3">
              <p className="flex items-start gap-2 font-semibold text-amber-ink">
                <TriangleAlert aria-hidden className="mt-1 size-5 shrink-0" />
                {t('resetWarning')}
              </p>
              <div className="flex flex-wrap gap-3">
                <Button variant="primary" disabled={visit.busy} onClick={start}>{t('resetStart')}</Button>
                <Button onClick={() => setConfirming(false)}>{t('cancel')}</Button>
              </div>
            </div>
          ) : (
            <Button type="submit" variant="approve" disabled={!consent || visit.busy || (visit.mode === 'api' && visit.audioOptions.length === 0)}>
              <Play aria-hidden className="size-5 rtl:-scale-x-100" />
              {t('startDemo')}
              <NextIcon aria-hidden className="size-5" />
            </Button>
          )}
          <p className="text-sm text-muted">{t('noOnboarding')}</p>
        </form>
      </Card>
    </>
  )
}
