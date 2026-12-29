import { ArrowLeft, ArrowRight, Check, FileText, Lock } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { ApiFailure, type ApiClient } from '../../api/client'
import type { CatalogService, Referral, ReferralExtras, Suggestions } from '../../api/types'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { PageHeader } from '../../components/ui/PageHeader'
import { useI18n } from '../../i18n/I18nProvider'
import type { Key } from '../../i18n/translations'
import { useNavigation } from '../../navigation/Navigation'
import { Stepper } from '../review/Stepper'
import { useVisit } from '../visit/visit'
import { CodeDialog } from './CodeDialog'
import { CategoryText, CodeStatus, ServiceCard, ServiceNamesView } from './ServiceBits'
import { ServiceSearch } from './ServiceSearch'
import { authorityKey, codeFor, codesOf } from './serviceView'

const patientCard: [Key, keyof Referral['patient_card']][] = [
  ['refWhere', 'where_to_book'],
  ['refCost', 'how_much'],
  ['refCoverageBy', 'coverage_confirmed_by'],
  ['refAppointmentBy', 'appointment_confirmed_by'],
]

const APPROVED_STATES = ['note_approved', 'referral_ready', 'completed']

/** The doctor's flow on real data: suggested service, search, code details, Form 17 (Yes or No), then the result. */
export function ReferralFlow() {
  const { t, lang } = useI18n()
  const { navigate } = useNavigation()
  const visit = useVisit()
  const BackIcon = lang === 'en' ? ArrowLeft : ArrowRight
  const state = visit.state
  const open = state !== null && APPROVED_STATES.includes(state)

  return (
    <>
      <PageHeader title={t('referralTitle')} note={t('rfDoctorDecides')}>
        {open ? <Badge tone="ok" icon={Check}>{t('stepApproved')}</Badge> : <Badge tone="warning" icon={Lock}>{t('refLocked')}</Badge>}
      </PageHeader>
      <Stepper />
      {!open ? (
        <Card className="space-y-3">
          <p className="font-semibold">{t('rfApproveFirst')}</p>
          <Button variant="primary" onClick={() => navigate('draft')}>
            <BackIcon aria-hidden className="size-5" />
            {t('backToDraft')}
          </Button>
        </Card>
      ) : state === 'referral_ready' && visit.referral ? (
        <ReferralResult referral={visit.referral} extras={visit.referralExtras ?? null} />
      ) : state === 'completed' ? (
        <Card><p className="text-lg font-semibold">{t('rfDone')}</p></Card>
      ) : (
        <Choose client={visit.client!} />
      )}
    </>
  )
}

function Choose({ client }: { client: ApiClient }) {
  const { t } = useI18n()
  const visit = useVisit()
  const [suggestions, setSuggestions] = useState<{ data?: Suggestions; error?: string }>({})
  const [chosen, setChosen] = useState<CatalogService | null>(null)

  useEffect(() => {
    let live = true
    const id = visit.encounterId
    if (!id) return
    client.suggestions(id).then(
      (data) => live && setSuggestions({ data }),
      (error) => live && setSuggestions({ error: error instanceof ApiFailure ? error.code : 'unexpected_error' }),
    )
    return () => {
      live = false
    }
  }, [client, visit.encounterId])

  const items = suggestions.data?.items ?? []
  const offered = items.flatMap((item) => item.suggestions)
  const review = items.flatMap((item) => item.needs_review)

  return (
    <>
      <Card aria-labelledby="suggested-title" className="space-y-3">
        <h2 id="suggested-title" className="text-xl font-bold">{t('rfSuggestedTitle')}</h2>
        <p className="text-sm text-muted">{t('rfSuggestedHint')}</p>
        {!suggestions.data && !suggestions.error && <p role="status">{t('rfLoading')}</p>}
        {suggestions.error && (
          <p role="alert" className="rounded-lg border border-amber-line bg-amber-soft p-3 text-amber-ink">
            {t('errorCode')}: <bdi dir="ltr"><code>{suggestions.error}</code></bdi>
          </p>
        )}
        {suggestions.data && offered.length === 0 && <p>{t('rfNoExplicit')}</p>}
        {offered.length > 0 && (
          <ul className="space-y-2">
            {offered.map((service) => (
              <ServiceCard key={service.service_id} service={service} chosen={chosen?.service_id === service.service_id} onChoose={setChosen} />
            ))}
          </ul>
        )}
        {review.length > 0 && (
          <ul className="space-y-2">
            {review.map((entry) => (
              <li key={entry.service_id} className="rounded-xl border border-dashed border-amber-line p-3">
                {entry.name && <ServiceNamesView names={entry.name} />}
                <p className="text-sm text-amber-ink">{t('rfNeedsReview')}</p>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <ServiceSearch client={client} chosenId={chosen?.service_id ?? null} onChoose={setChosen} />

      {chosen && <Selected key={chosen.service_id} client={client} service={chosen} />}
      {!chosen && (
        <Card>
          <Button disabled={visit.busy} onClick={() => void visit.completeWithoutReferral()}>{t('rfNoReferral')}</Button>
        </Card>
      )}
    </>
  )
}

/** The chosen service with its codes from the catalog, the required Form 17 answer, and the final buttons. */
function Selected({ client, service }: { client: ApiClient; service: CatalogService }) {
  const { t } = useI18n()
  const visit = useVisit()
  const [details, setDetails] = useState<{ data?: CatalogService; error?: string }>({})
  const [form17, setForm17] = useState<boolean | null>(null)
  const [dialog, setDialog] = useState(false)
  const opener = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    let live = true
    client.service(service.service_id).then(
      (data) => live && setDetails({ data }),
      (error) => live && setDetails({ error: error instanceof ApiFailure ? error.code : 'unexpected_error' }),
    )
    return () => {
      live = false
    }
  }, [client, service.service_id])

  const shown = details.data ?? service
  const codes = codesOf(shown)
  const moh = codeFor(codes, 'moh')
  const ready = details.data !== undefined && form17 !== null && !visit.busy

  return (
    <Card aria-labelledby="selected-title" className="space-y-4">
      <h2 id="selected-title" className="text-xl font-bold">{t('rfSelectedTitle')}</h2>
      <ServiceNamesView names={shown.name} arSource={shown.name_ar_source} />
      <div className="flex flex-wrap items-center gap-2">
        {shown.category && <Badge><span>{t('rfCategory')}: <CategoryText category={shown.category} /></span></Badge>}
        {moh ? (
          <>
            <span>{t('rfMohCode')}: <bdi dir="ltr" className="font-semibold">{moh.code}</bdi></span>
            <CodeStatus status={moh.verification_status} />
          </>
        ) : (
          details.data && <span className="text-muted">{t('rfAwaiting')}</span>
        )}
        <Button ref={opener} disabled={!details.data} onClick={() => setDialog(true)}>
          <FileText aria-hidden className="size-5" />
          {t('rfCodeDetails')}
        </Button>
      </div>
      {details.error && (
        <p role="alert" className="rounded-lg border border-amber-line bg-amber-soft p-3 text-amber-ink">
          {t('errorCode')}: <bdi dir="ltr"><code>{details.error}</code></bdi>
        </p>
      )}
      {dialog && <CodeDialog codes={codes} onClose={() => setDialog(false)} />}

      <fieldset className="space-y-2">
        <legend className="font-semibold">{t('rfForm17Q')}</legend>
        <div className="flex flex-wrap gap-3">
          {([true, false] as const).map((value) => (
            <label key={String(value)} className="flex min-h-11 items-center gap-2 rounded-lg border border-oat px-4">
              <input
                type="radio"
                name="form17"
                required
                checked={form17 === value}
                onChange={() => setForm17(value)}
                className="size-5 accent-olive"
              />
              {t(value ? 'rfYes' : 'rfNo')}
            </label>
          ))}
        </div>
        {form17 === null && <p className="text-sm text-muted">{t('rfForm17Req')}</p>}
      </fieldset>

      <div className="flex flex-wrap gap-3">
        <Button
          variant="approve"
          disabled={!ready}
          onClick={() => form17 !== null && void visit.createReferral(service.service_id, form17)}
        >
          <Check aria-hidden className="size-5" />
          {t('rfCreate')}
        </Button>
        <Button disabled={visit.busy} onClick={() => void visit.completeWithoutReferral()}>{t('rfNoReferral')}</Button>
      </div>
    </Card>
  )
}

function ReferralResult({ referral, extras }: { referral: Referral; extras: ReferralExtras | null }) {
  const { t } = useI18n()
  const secretary = (referral.next_step ?? (referral.needs_form17 ? 'secretary' : 'referral_ready')) === 'secretary'
  return (
    <Card aria-labelledby="result-title" className="space-y-4">
      <h2 id="result-title" className="text-sm font-semibold uppercase text-muted">{t('rfResultTitle')}</h2>
      <p role="status" className="flex items-center gap-2 text-2xl font-bold">
        <Check aria-hidden className="size-7 shrink-0 text-olive" />
        {t(secretary ? 'rfGoSecretary' : 'rfReady')}
      </p>
      <ServiceNamesView names={extras?.full_name ?? referral.service.name} arSource={extras?.name_ar_source} />
      <ul className="space-y-1">
        {referral.service.codes.map((c) => {
          const key = authorityKey(c.authority)
          return (
            <li key={`${c.authority}-${c.code}`} className="flex flex-wrap items-center gap-2">
              <span className="font-semibold">{key ? t(key) : c.authority.toUpperCase()}</span>
              <bdi dir="ltr">{c.code}</bdi>
              <CodeStatus status={c.verification_status} />
            </li>
          )
        })}
      </ul>
      {extras?.tariffs && (
        <div>
          <p className="font-semibold">{t('rfTariffs')}</p>
          <ul>
            {(['A', 'B', 'C'] as const).map((tier) => {
              const price = extras.tariffs![`price_${tier}`]
              return (
                <li key={tier}>
                  {t('rfTariffName')} <bdi dir="ltr">{tier}</bdi>:{' '}
                  {price === null ? t('rfTariffMissing') : <bdi dir="ltr">₪{price}</bdi>}
                </li>
              )
            })}
          </ul>
          <p className="text-sm text-muted"><bdi dir="ltr">{extras.tariffs.effective_date}</bdi></p>
        </div>
      )}
      {referral.required_actions && referral.required_actions.length > 0 && (
        <div>
          <p className="font-semibold">{t('rfRequired')}</p>
          <ul className="list-disc ps-6">
            {referral.required_actions.map((action) => <li key={action} dir="auto">{action}</li>)}
          </ul>
        </div>
      )}
      {referral.service.locations[0] && (
        <p>
          <span className="font-semibold">{t('rfLocation')}: </span>
          <span dir="auto">{referral.service.locations[0].name}</span>
        </p>
      )}
      <dl className="divide-y divide-oat rounded-xl border border-oat">
        {patientCard.map(([label, field]) => (
          <div key={label} className="flex flex-wrap justify-between gap-2 p-3">
            <dt className="font-semibold">{t(label)}</dt>
            <dd dir="auto" className="text-muted">{String(referral.patient_card[field] ?? '')}</dd>
          </div>
        ))}
      </dl>
    </Card>
  )
}
