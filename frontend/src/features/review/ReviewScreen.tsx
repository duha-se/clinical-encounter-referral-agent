import { ConsultationArt } from '../../components/shell/ConsultationArt'
import { useI18n } from '../../i18n/I18nProvider'
import { ApprovalBar } from './ApprovalBar'
import { DraftPanel } from './DraftPanel'
import { EvidencePanel } from './EvidencePanel'
import { Stepper } from './Stepper'
import { useReviewState } from './useReviewState'

export function ReviewScreen() {
  const { t, lang } = useI18n()
  const review = useReviewState(lang)

  return (
    <>
      <div className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold">{t('title')}</h1>
          <p className="text-muted">{t('syntheticNotice')}</p>
        </div>
        <ConsultationArt className="hidden w-56 shrink-0 sm:block xl:w-60" />
      </div>
      <Stepper />
      {review.transcriptChanged && (
        <p role="note" className="rounded-xl border border-amber-line bg-amber-soft p-3 font-semibold text-amber-ink">
          {t('notRegenerated')}
        </p>
      )}
      <div className="grid gap-4 lg:grid-cols-[3fr_2fr]">
        {/* key: an unsaved edit must not survive a language switch */}
        <DraftPanel key={lang} review={review} />
        <EvidencePanel segments={review.evidence} />
      </div>
      <ApprovalBar review={review} />
    </>
  )
}
