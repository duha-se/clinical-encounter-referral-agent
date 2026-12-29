import { AudioLines } from 'lucide-react'
import { Badge } from '../../components/ui/Badge'
import { Card } from '../../components/ui/Card'
import { clock, segmentLabel } from '../../domain/transcript'
import type { Segment } from '../../domain/types'
import { useI18n } from '../../i18n/I18nProvider'

export function EvidencePanel({ segments }: { segments: Segment[] }) {
  const { t } = useI18n()
  return (
    <Card id="evidence-panel" aria-labelledby="evidence-title" className="self-start">
      <h2 id="evidence-title" className="flex items-center gap-2 text-xl font-bold">
        <AudioLines aria-hidden className="size-6" />
        {t('evidence')}
      </h2>
      <p className="mb-4 text-muted">{t('evidenceHint')}</p>
      <div aria-live="polite">
        {segments.length === 0 ? (
          <p className="rounded-xl border border-oat p-4">{t('noEvidence')}</p>
        ) : (
          <ul className="divide-y divide-oat rounded-xl border border-oat">
            {segments.map((s) => (
              <li key={s.id} className="space-y-3 p-4">
                <div className="flex flex-wrap justify-between gap-2">
                  <Badge>{t(s.speaker ?? 'unknown')}</Badge>
                  <Badge tone="ok">
                    <bdi dir="ltr">{clock(s.start)}–{clock(s.end)}</bdi>
                  </Badge>
                </div>
                <blockquote dir="auto" className="text-lg">“{s.text}”</blockquote>
                <p className="text-sm text-muted">
                  {t('source')} (<bdi dir="ltr">{segmentLabel(s.id)}</bdi>)
                </p>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Card>
  )
}
