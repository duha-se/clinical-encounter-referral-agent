import { CircleCheck, Forward } from 'lucide-react'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { useText } from '../text'
import { Alert } from '../ui'
import type { VisitApi } from './VisitScreen'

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
          <div><dt className="text-sm text-muted">{t('service')}</dt><dd className="font-semibold">{referral.service?.name?.[lang] ?? '—'}</dd></div>
          <div><dt className="text-sm text-muted">{t('locations')}</dt><dd>{(referral.service?.locations ?? []).map((l: { name: string }) => l.name).join(' · ') || '—'}</dd></div>
          <div><dt className="text-sm text-muted">{t('copay')}</dt><dd>{referral.copay?.exempt ? '0' : referral.copay?.amount ?? '—'} {referral.copay?.currency ?? ''}</dd></div>
          <div><dt className="text-sm text-muted">{t('form17')}</dt><dd>{t(referral.needs_form17 ? 'yes' : 'no')}</dd></div>
          {referral.patient_card && (
            <div className="sm:col-span-2"><dt className="text-sm text-muted">{t('patientCard')}</dt>
              <dd dir="rtl" className="whitespace-pre-line">{Object.values(referral.patient_card).flat().join('\n')}</dd></div>
          )}
        </dl>
      )}
      {approved && (
        <div className="flex flex-wrap gap-2">
          {visit.referral_module && <Button variant="primary" disabled={ctx.busy} onClick={() => void ctx.run('POST', '/referral')}><Forward aria-hidden className="size-5 rtl:-scale-x-100" />{t('requestReferral')}</Button>}
          <Button data-testid="complete" variant={visit.referral_module ? 'secondary' : 'approve'} disabled={ctx.busy} onClick={() => void ctx.run('POST', '/complete')}><CircleCheck aria-hidden className="size-5" />{t('completeWithout')}</Button>
        </div>
      )}
      {!approved && visit.phase !== 'completed' && !referral && visit.phase !== 'referral_ready' && <p className="text-muted">{t('referralLocked')}</p>}
    </Card>
  )
}
