import { ArrowLeft, ArrowRight } from 'lucide-react'
import { ConsultationArt } from '../../components/shell/ConsultationArt'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { useI18n } from '../../i18n/I18nProvider'
import { useNavigation } from '../../navigation/Navigation'
import { NoVisit } from '../visit/NoVisit'
import { useVisit } from '../visit/visit'
import { ApprovalBar } from './ApprovalBar'
import { DraftPanel } from './DraftPanel'
import { EvidencePanel } from './EvidencePanel'
import { Stepper } from './Stepper'
import { useReviewState } from './useReviewState'

export function ReviewScreen() {
  const visit = useVisit()
  if (!visit.started) return <NoVisit />
  return visit.hasDraft ? <Draft /> : <NoDraft />
}

/** API mode: the visit exists but the documentation agent has not drafted a note yet (or the draft was discarded). */
function NoDraft() {
  const { t, lang } = useI18n()
  const { navigate } = useNavigation()
  const visit = useVisit()
  const BackIcon = lang === 'en' ? ArrowLeft : ArrowRight
  return (
    <>
      <div className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold">{t('title')}</h1>
          <p className="text-muted">{t('apiNotice')}</p>
        </div>
      </div>
      <Stepper />
      <Card className="space-y-3">
        <h2 className="text-xl font-bold">{t('noDraftTitle')}</h2>
        <p>{t(visit.noteInvalidated ? 'draftInvalidated' : 'noDraftText')}</p>
        <div className="flex flex-wrap gap-3">
          <Button onClick={() => navigate('transcript')}>
            <BackIcon aria-hidden className="size-5" />
            {t('back')}
          </Button>
          <Button variant="primary" disabled={visit.busy} onClick={() => void visit.draftNote()}>
            {visit.busy ? t('working') : t('createDraft')}
          </Button>
        </div>
      </Card>
    </>
  )
}

function Draft() {
  const { t, lang } = useI18n()
  const review = useReviewState(lang)

  return (
    <>
      <div className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold">{t('title')}</h1>
          <p className="text-muted">{t(review.mode === 'api' ? 'apiNotice' : 'syntheticNotice')}</p>
        </div>
        <ConsultationArt className="hidden w-56 shrink-0 sm:block xl:w-60" />
      </div>
      <Stepper />
      {review.transcriptChanged && review.mode === 'demo' && (
        <p role="note" className="rounded-xl border border-amber-line bg-amber-soft p-3 font-semibold text-amber-ink">
          {t('notRegenerated')}
        </p>
      )}
      {review.empty ? (
        <Card><p>{t('noDraftText')}</p></Card>
      ) : (
        <>
          <div className="grid gap-4 lg:grid-cols-[3fr_2fr]">
            {/* key: an unsaved edit must not survive a language switch */}
            <DraftPanel key={lang} review={review} />
            <EvidencePanel segments={review.evidence} />
          </div>
          <ApprovalBar review={review} />
        </>
      )}
    </>
  )
}
