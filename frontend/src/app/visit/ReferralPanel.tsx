import { CircleCheck, Forward } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { api, ApiError } from '../api/client'
import { useText } from '../text'
import { Alert, Field, inputClass } from '../ui'
import type { VisitApi } from './VisitScreen'

type Names = { name_ar: string; name_en: string; name_he: string; name_ar_source: string }
type Service = Names & { id: string; code: string; price_A?: number | null; price_B?: number | null; price_C?: number | null }
type Found = { status: string; results: Service[]; excluded: (Names & { id: string })[] }

function ServiceNames({ service }: { service: Names }) {
  const { t } = useText()
  return (
    <div className="min-w-0 break-words">
      <p lang="ar" dir="rtl" className="font-semibold text-start">{service.name_ar} {service.name_ar_source.startsWith('machine') && <Badge tone="warning">{t('serviceMachine')}</Badge>}</p>
      <p lang="en" dir="ltr" className="text-sm text-start">{service.name_en}</p>
      <p lang="he" dir="rtl" className="text-sm text-start">{service.name_he}</p>
    </div>
  )
}

type Prices = { price_A?: number | null; price_B?: number | null; price_C?: number | null }

/** The three rates of the price list, as the file gives them: no copay is computed. */
function Tariffs({ prices }: { prices: Prices }) {
  const { t } = useText()
  const price = (value: number | null | undefined) =>
    value === undefined ? '…' : value === null ? t('tariffMissing') : value === 0 ? t('tariffNone') : <bdi dir="ltr">{value} ₪</bdi>
  return (
    <div className="space-y-2 rounded-xl border border-oat p-3">
      <p className="text-sm font-semibold">{t('tariffsNote')}</p>
      <dl className="grid gap-2 sm:grid-cols-3">
        {(['A', 'B', 'C'] as const).map((k) => (
          <div key={k} data-testid={`tariff-${k}`}><dt className="text-sm text-muted">{t(`tariff${k}`)}</dt><dd className="font-semibold">{price(prices[`price_${k}`])}</dd></div>
        ))}
      </dl>
    </div>
  )
}

/** The doctor searches, picks a code and answers the Form 17 question. Nothing is preselected; "Prepare referral"
 * sends the two to the visit. Without the referral module the search still works and nothing can be sent. */
function ServiceSearch({ ctx }: { ctx: VisitApi }) {
  const { t, errorText } = useText()
  const [query, setQuery] = useState('')
  const [found, setFound] = useState<Found | null>(null)
  const [searching, setSearching] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [chosen, setChosen] = useState<Service | null>(null)
  const [form17, setForm17] = useState<boolean | null>(null)
  const q = query.trim()

  useEffect(() => {
    setFound(null)
    setError(null)
    setSearching(false)
    if (q.length < 2 || chosen) return
    let stale = false  // an answer to an earlier text is dropped
    const timer = setTimeout(() => {
      setSearching(true)
      api<Found>('GET', `/services/search?q=${encodeURIComponent(q)}`)
        .then((r) => { if (!stale) setFound(r) })
        .catch((e) => { if (!stale) setError(e instanceof ApiError ? e.code : 'generic') })
        .finally(() => { if (!stale) setSearching(false) })
    }, 300)
    return () => { stale = true; clearTimeout(timer) }
  }, [q, chosen])

  // the tariffs are asked for only after "yes"
  useEffect(() => {
    if (!form17 || !chosen || chosen.price_A !== undefined) return
    let stale = false
    api<Service>('GET', `/services/${encodeURIComponent(chosen.id)}?tariffs=true`)
      .then((r) => { if (!stale) setChosen(r) })
      .catch((e) => { if (!stale) setError(e instanceof ApiError ? e.code : 'generic') })
    return () => { stale = true }
  }, [form17, chosen])

  const choose = (service: Service | null) => { setChosen(service); setForm17(null) }

  return (
    <div className="space-y-3" data-testid="service-search">
      {!chosen && (
        <>
          <Field label={t('serviceSearch')} hint={t('serviceSearchHint')}>
            <input type="search" dir="auto" maxLength={200} autoComplete="off" className={inputClass} value={query} onChange={(e) => setQuery(e.target.value)} />
          </Field>
          {searching && <p role="status" className="text-muted">{t('serviceSearching')}</p>}
          {found?.status === 'needs_review' && <Alert tone="warning">{t('serviceReview')}</Alert>}
          {found && found.results.length === 0 && <Alert>{t('serviceNone')}</Alert>}
          {found && found.results.length > 0 && (
            <ul className="max-h-96 space-y-2 overflow-y-auto">
              {found.results.map((r) => (
                <li key={r.id} className="flex items-start justify-between gap-3 rounded-xl border border-oat p-3">
                  <ServiceNames service={r} />
                  <div className="flex shrink-0 flex-col items-end gap-2">
                    <bdi dir="ltr" className="font-mono font-bold">{r.code}</bdi>
                    <Button onClick={() => choose(r)} aria-label={`${t('serviceChoose')} ${r.code}`}>{t('serviceChoose')}</Button>
                  </div>
                </li>
              ))}
            </ul>
          )}
          {found && found.excluded.length > 0 && (
            <div className="space-y-2 text-muted"><p className="text-sm">{t('serviceExcluded')}</p>
              <ul className="space-y-2">{found.excluded.map((r) => <li key={r.id} className="rounded-xl border border-dashed border-oat p-3"><ServiceNames service={r} /></li>)}</ul>
            </div>
          )}
        </>
      )}
      {chosen && (
        <div className="space-y-3">
          <div className="space-y-2 rounded-xl border border-sage bg-sage-soft p-3">
            <p className="text-sm text-muted">{t('serviceChosen')} · <bdi dir="ltr" className="font-mono font-bold">{chosen.code}</bdi></p>
            <ServiceNames service={chosen} />
            <Button onClick={() => choose(null)}>{t('serviceChange')}</Button>
          </div>
          <fieldset className="space-y-2">
            <legend className="font-semibold">{t('form17Question')}</legend>
            <div className="flex gap-2">
              {[true, false].map((answer) => (
                <Button key={String(answer)} variant={form17 === answer ? 'primary' : 'secondary'} aria-pressed={form17 === answer} onClick={() => setForm17(answer)}>{t(answer ? 'yes' : 'no')}</Button>
              ))}
            </div>
          </fieldset>
          {form17 === true && (
            <>
              <Tariffs prices={chosen} />
              <Alert tone="warning">{t('serviceSecretary')}</Alert>
            </>
          )}
          {ctx.visit.referral_module && (
            <Button variant="primary" disabled={ctx.busy || form17 === null}
              onClick={() => void ctx.run('POST', '/referral', { service_code: chosen.code, needs_form17: form17 })}>
              <Forward aria-hidden className="size-5 rtl:-scale-x-100" />{t('requestReferral')}
            </Button>
          )}
        </div>
      )}
      {error && <Alert tone="error">{errorText(error)}</Alert>}
    </div>
  )
}

/** Shows only what the referral module really produced. Without the module nothing is shown as if it were real. */
export function ReferralPanel({ ctx }: { ctx: VisitApi }) {
  const { t, lang } = useText()
  const { visit } = ctx
  const referral = visit.encounter?.referral ?? null
  const approved = visit.phase === 'note_approved'
  return (
    <Card className="space-y-4">
      <h2 className="text-xl font-bold">{t('referralTitle')}</h2>
      {visit.phase === 'completed' && <Alert tone="success">{t('visitCompleted')}</Alert>}
      {!visit.referral_module && !referral && <Alert tone="warning" title={t('referralMissingTitle')}>{t('referralMissingText')}</Alert>}
      {referral && (
        <dl className="grid gap-3 sm:grid-cols-2">
          <div><dt className="text-sm text-muted">{t('service')}</dt><dd className="font-semibold">{referral.service?.name?.[lang] ?? '—'}{' '}
            {(referral.service?.codes ?? []).map((c: { code: string }) => <bdi key={c.code} dir="ltr" className="font-mono">{c.code} </bdi>)}
            {lang === 'ar' && referral.service?.name_ar_source?.startsWith('machine') && <Badge tone="warning">{t('serviceMachine')}</Badge>}</dd></div>
          <div><dt className="text-sm text-muted">{t('locations')}</dt><dd>{(referral.service?.locations ?? []).map((l: { name: string }) => l.name).join(' · ') || '—'}</dd></div>
          <div><dt className="text-sm text-muted">{t('copay')}</dt><dd>{referral.copay?.exempt ? '0' : referral.copay?.amount ?? '—'} {referral.copay?.exempt || referral.copay?.amount != null ? referral.copay.currency : ''}</dd></div>
          <div><dt className="text-sm text-muted">{t('form17')}</dt><dd>{t(referral.needs_form17 ? 'yes' : 'no')}</dd></div>
          {referral.patient_card && (
            <div className="sm:col-span-2"><dt className="text-sm text-muted">{t('patientCard')}</dt>
              <dd dir="rtl" className="whitespace-pre-line">{Object.values(referral.patient_card).flat().join('\n')}</dd></div>
          )}
        </dl>
      )}
      {referral?.next_step === 'referral_ready' && <Alert tone="success">{t('serviceReady')}</Alert>}
      {referral?.next_step === 'secretary' && (
        <>
          <Tariffs prices={referral.tariffs ?? { price_A: null, price_B: null, price_C: null }} />
          <Alert tone="warning">{t('serviceSecretary')}</Alert>
        </>
      )}
      {approved && !referral && <ServiceSearch key={visit.id} ctx={ctx} />}
      {approved && (
        <div className="flex flex-wrap gap-2">
          <Button data-testid="complete" variant={visit.referral_module ? 'secondary' : 'approve'} disabled={ctx.busy} onClick={() => void ctx.run('POST', '/complete')}><CircleCheck aria-hidden className="size-5" />{t('completeWithout')}</Button>
        </div>
      )}
      {!approved && visit.phase !== 'completed' && !referral && visit.phase !== 'referral_ready' && <p className="text-muted">{t('referralLocked')}</p>}
    </Card>
  )
}
