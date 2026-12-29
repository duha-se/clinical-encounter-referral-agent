import { TriangleAlert } from 'lucide-react'
import { useVisit } from '../../features/visit/visit'
import { useI18n } from '../../i18n/I18nProvider'
import { Button } from './Button'

/** A refusal from the server: its static reason codes, exactly as sent. Never patient text. */
export function ProblemNote() {
  const { t } = useI18n()
  const { problem, dismissProblem } = useVisit()
  if (!problem) return null
  const codes = [problem.code, ...problem.reasons.filter((r) => r !== problem.code)]
  return (
    <div role="alert" className="space-y-2 rounded-xl border border-amber-line bg-amber-soft p-3 text-amber-ink">
      <p className="flex items-start gap-2 font-semibold">
        <TriangleAlert aria-hidden className="mt-1 size-5 shrink-0" />
        {t('errorTitle')}
      </p>
      <p>
        {t('errorCode')}: <bdi dir="ltr"><code>{codes.join(', ')}</code></bdi>
      </p>
      <Button onClick={dismissProblem}>{t('dismiss')}</Button>
    </div>
  )
}
