import { Check, CircleAlert, TriangleAlert } from 'lucide-react'
import { Badge } from '../../components/ui/Badge'
import { Card } from '../../components/ui/Card'
import { clock, isLowConfidence, needsReview, segmentLabel } from '../../domain/transcript'
import type { Segment } from '../../domain/types'
import { useI18n } from '../../i18n/I18nProvider'

interface Props {
  segments: Segment[]
  selectedId: number
  unsaved: Set<number>
  onSelect: (id: number) => void
}

export function SegmentList({ segments, selectedId, unsaved, onSelect }: Props) {
  const { t, locale } = useI18n()
  const percent = new Intl.NumberFormat(locale, { style: 'percent' })

  return (
    <Card aria-labelledby="segments-title">
      <h2 id="segments-title" className="mb-3 text-xl font-bold">{t('segments')}</h2>
      <ol className="divide-y divide-oat rounded-xl border border-oat">
        {segments.map((s) => (
          <li key={s.id}>
            <button
              type="button"
              aria-pressed={s.id === selectedId}
              aria-controls="segment-editor"
              onClick={() => onSelect(s.id)}
              className={`block w-full space-y-2 border-s-4 p-3 text-start ${s.id === selectedId ? 'border-olive bg-sage-soft/70' : 'border-transparent hover:bg-ivory'}`}
            >
              <span className="flex flex-wrap items-center gap-2">
                <bdi dir="ltr" className="font-semibold tabular-nums">{clock(s.start)}–{clock(s.end)}</bdi>
                <Badge>{t(s.speaker ?? 'unknown')}</Badge>
                {s.confidence !== undefined && (
                  <Badge tone={isLowConfidence(s) ? 'warning' : 'neutral'} icon={isLowConfidence(s) ? TriangleAlert : undefined}>
                    {t(isLowConfidence(s) ? 'lowConfidenceLabel' : 'confidence')}: {percent.format(s.confidence)}
                  </Badge>
                )}
                {needsReview(s) ? (
                  <Badge tone="warning" icon={CircleAlert}>{t('statusPending')}</Badge>
                ) : (
                  s.corrected && <Badge tone="ok" icon={Check}>{t('segmentReviewed')}</Badge>
                )}
                {unsaved.has(s.id) && <Badge tone="warning" icon={CircleAlert}>{t('unsaved')}</Badge>}
                <bdi dir="ltr" className="ms-auto text-sm text-muted">{segmentLabel(s.id)}</bdi>
              </span>
              <span dir="auto" className="block text-lg">{s.text}</span>
            </button>
          </li>
        ))}
      </ol>
    </Card>
  )
}
