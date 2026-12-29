import { ArrowLeft, ArrowRight, BriefcaseMedical, Check, FileText, HandHelping, Lock, MapPin, TriangleAlert, Wallet } from 'lucide-react'
import { useEffect } from 'react'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { PageHeader } from '../../components/ui/PageHeader'
import { useI18n } from '../../i18n/I18nProvider'
import type { Key } from '../../i18n/translations'
import { useNavigation } from '../../navigation/Navigation'
import { useDemoStore } from '../demo/DemoStore'
import { Stepper } from '../review/Stepper'

/** One card per part of schemas/referral.schema.json. No values are invented. */
const cards = [
  { title: 'refService', icon: MapPin, value: 'refNoService' },
  { title: 'refForm17', icon: FileText, value: 'refUndetermined' },
  { title: 'refCopay', icon: Wallet, value: 'refNoPrice' },
  { title: 'refBring', icon: BriefcaseMedical, value: 'refUndetermined' },
  { title: 'refSupport', icon: HandHelping, value: 'refUndetermined' },
] as const

const patientCard: Key[] = ['refWhere', 'refBring', 'refCost', 'refCoverageBy', 'refAppointmentBy']

export function ReferralScreen() {
  const { t, lang } = useI18n()
  const { navigate } = useNavigation()
  const { approved, draftStale, recordReferralPreview } = useDemoStore()
  const locked = !approved || draftStale
  const BackIcon = lang === 'en' ? ArrowLeft : ArrowRight

  useEffect(() => {
    if (!locked) recordReferralPreview()
  }, [locked, recordReferralPreview])

  return (
    <>
      <PageHeader title={t('referralTitle')} note={t('referralNotice')}>
        {locked ? (
          <Badge tone="warning" icon={Lock}>{t('refLocked')}</Badge>
        ) : (
          <Badge tone="ok" icon={Check}>{t('stepDemoApproved')}</Badge>
        )}
      </PageHeader>
      <Stepper />
      {locked ? (
        <Card className="space-y-3">
          <p className="flex items-start gap-2 font-semibold text-amber-ink">
            <TriangleAlert aria-hidden className="mt-1 size-5 shrink-0" />
            {t(draftStale ? 'draftStale' : 'refNeedsApproval')}
          </p>
          <Button variant="primary" onClick={() => navigate('draft')}>
            <BackIcon aria-hidden className="size-5" />
            {t('backToDraft')}
          </Button>
        </Card>
      ) : (
        <Card>
          <h2 className="text-xl font-bold">{t('refNoServiceTitle')}</h2>
          <p>{t('refNoServiceText')}</p>
        </Card>
      )}

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
        {cards.map(({ title, icon: Icon, value }) => (
          <Card key={title}>
            <h2 className="flex items-center gap-2 text-lg font-bold">
              <Icon aria-hidden className="size-5 shrink-0" />
              {t(title)}
            </h2>
            <p className="mt-2 text-muted">{t(locked ? 'refLocked' : value)}</p>
          </Card>
        ))}
        <Card>
          <h2 className="text-lg font-bold">{t('refNext')}</h2>
          <p className="mt-2 text-muted">{t(locked ? 'refNextLocked' : 'refNextOpen')}</p>
        </Card>
      </div>

      <Card aria-labelledby="patient-card-title" className="border-dashed">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 id="patient-card-title" className="text-xl font-bold">{t('refPatientCard')}</h2>
          <Badge tone="warning">{t('refNotSent')}</Badge>
        </div>
        <dl className="mt-3 divide-y divide-oat">
          {patientCard.map((label) => (
            <div key={label} className="flex flex-wrap justify-between gap-2 py-2">
              <dt className="font-semibold">{t(label)}</dt>
              <dd className="text-muted">{t(locked ? 'refLocked' : 'refUndetermined')}</dd>
            </div>
          ))}
        </dl>
      </Card>
    </>
  )
}
