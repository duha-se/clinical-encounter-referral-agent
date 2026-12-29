import { ArrowLeft, ArrowRight, Check, Lock, TriangleAlert } from 'lucide-react'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { useI18n } from '../../i18n/I18nProvider'
import { useNavigation } from '../../navigation/Navigation'
import type { ReviewState } from './useReviewState'

const blockerText = {
  suggestions_unreviewed: 'onePending',
  low_confidence_uncorrected: 'lowConfidence',
  draft_stale: 'draftStale',
} as const

export function ApprovalBar({ review }: { review: ReviewState }) {
  const { t, lang } = useI18n()
  const { navigate } = useNavigation()
  const BackIcon = lang === 'en' ? ArrowLeft : ArrowRight
  const NextIcon = lang === 'en' ? ArrowRight : ArrowLeft
  const { blockers, approved } = review
  const ApproveIcon = blockers.length > 0 ? Lock : Check

  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Button onClick={() => navigate('transcript')}>
          <BackIcon aria-hidden className="size-5" />
          {t('back')}
        </Button>
        <div id="approval-status" className="flex flex-wrap gap-2">
          {blockers.length === 0 ? (
            <Badge tone="ok" icon={Check}>{t('ready')}</Badge>
          ) : (
            blockers.map((b) => (
              <Badge key={b.code} tone="warning" icon={TriangleAlert}>
                {t(blockerText[b.code])}
              </Badge>
            ))
          )}
        </div>
        <Button variant="approve" disabled={blockers.length > 0 || review.busy} aria-describedby="approval-status" onClick={() => void review.approve()}>
          <ApproveIcon aria-hidden className="size-5" />
          {t('approve')}
        </Button>
      </div>
      <p role="status" className={approved ? 'rounded-lg bg-sage-soft p-3 font-semibold' : 'sr-only'}>
        {approved ? t(review.mode === 'api' ? 'apiApproved' : 'demoApproved') : ''}
      </p>
      {approved && (
        <Button onClick={() => navigate('referral')}>
          {t('toReferral')}
          <NextIcon aria-hidden className="size-5" />
        </Button>
      )}
      <p className="text-sm text-muted">{t(review.mode === 'api' ? 'apiGateNotice' : 'gateNotice')}</p>
    </Card>
  )
}
