import { Check } from 'lucide-react'
import { useI18n } from '../../i18n/I18nProvider'
import type { Key } from '../../i18n/translations'
import { Card } from '../../components/ui/Card'
import { needsReview } from '../../domain/transcript'
import { useNavigation } from '../../navigation/Navigation'
import { useVisit } from '../visit/visit'

export function Stepper() {
  const { t, lang } = useI18n()
  const { page } = useNavigation()
  const store = useVisit()
  const open = store.segments(lang).some(needsReview)
  const approved = store.approved && !store.draftStale

  type Step = { label: Key; status: Key; state: 'done' | 'current' | 'next' }
  const transcript: Step =
    page === 'transcript'
      ? { label: 'stepTranscript', status: 'stepDraftStatus', state: 'current' }
      : open
        ? { label: 'stepTranscript', status: 'statusPending', state: 'next' }
        : { label: 'stepTranscript', status: 'stepTranscriptStatus', state: 'done' }
  const draft: Step = store.draftStale
    ? { label: 'stepDraft', status: 'stepStale', state: page === 'draft' ? 'current' : 'next' }
    : approved
      ? { label: 'stepDraft', status: store.mode === 'api' ? 'stepApproved' : 'stepDemoApproved', state: 'done' }
      : page === 'draft'
        ? { label: 'stepDraft', status: 'stepDraftStatus', state: 'current' }
        : { label: 'stepDraft', status: 'stepReferralStatus', state: 'next' }
  const referral: Step =
    page === 'referral'
      ? { label: 'stepReferral', status: approved ? 'stepPreview' : 'refLocked', state: 'current' }
      : { label: 'stepReferral', status: page === 'draft' ? 'stepReferralStatus' : 'stepLater', state: 'next' }
  const steps = [transcript, draft, referral]

  return (
    <Card aria-label={t('progress')}>
      <ol className="flex flex-col gap-3 sm:flex-row sm:items-center">
        {steps.map((step, i) => (
          <li
            key={step.label}
            aria-current={step.state === 'current' ? 'step' : undefined}
            className="flex items-center gap-3 sm:flex-1 sm:last:flex-none"
          >
            <span
              aria-hidden
              className={`grid size-10 shrink-0 place-items-center rounded-full border font-bold ${step.state === 'next' ? 'border-muted text-muted' : 'border-olive bg-olive text-white'}`}
            >
              {step.state === 'done' ? <Check className="size-5" /> : i + 1}
            </span>
            <span>
              <span className="block font-bold">{t(step.label)}</span>
              <span className="block text-sm text-muted">{t(step.status)}</span>
            </span>
            {i < steps.length - 1 && (
              <span aria-hidden className={`mx-2 hidden h-0.5 flex-1 sm:block ${step.state === 'done' ? 'bg-olive' : 'bg-oat'}`} />
            )}
          </li>
        ))}
      </ol>
    </Card>
  )
}
