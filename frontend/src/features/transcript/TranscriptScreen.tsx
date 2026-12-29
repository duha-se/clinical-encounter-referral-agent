import { ArrowLeft, ArrowRight, Check, TriangleAlert } from 'lucide-react'
import { useState } from 'react'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { needsReview } from '../../domain/transcript'
import { useI18n } from '../../i18n/I18nProvider'
import { useNavigation } from '../../navigation/Navigation'
import { NoVisit } from '../visit/NoVisit'
import { useVisit } from '../visit/visit'
import { Stepper } from '../review/Stepper'
import { SegmentEditor } from './SegmentEditor'
import { SegmentList } from './SegmentList'

export function TranscriptScreen() {
  const visit = useVisit()
  return visit.started ? <Transcript /> : <NoVisit />
}

function Transcript() {
  const { t, lang } = useI18n()
  const { navigate } = useNavigation()
  const store = useVisit()
  const segments = store.segments(lang)
  const [selectedId, setSelectedId] = useState(() => (segments.find(needsReview) ?? segments[0]).id)

  const selected = segments.find((s) => s.id === selectedId) ?? segments[0]
  const pending = segments.filter(needsReview).length
  const unsaved = new Set(Object.keys(store.drafts).map(Number))
  const blocked = pending > 0 || unsaved.size > 0
  const NextIcon = lang === 'en' ? ArrowRight : ArrowLeft

  const select = (id: number) => {
    setSelectedId(id)
    document.getElementById('editor-title')?.focus()
  }

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-3xl font-bold">{t('transcriptTitle')}</h1>
          <p className="text-muted">{t(store.mode === 'api' ? 'apiNotice' : 'syntheticNotice')}</p>
        </div>
        <Badge>{t('demoVisit')}</Badge>
      </div>
      <Stepper />
      <div className="grid gap-4 lg:grid-cols-[3fr_2fr]">
        <SegmentList segments={segments} selectedId={selectedId} unsaved={unsaved} onSelect={select} />
        <SegmentEditor segment={selected} />
      </div>
      <Card className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div id="transcript-status" role="status" className="flex flex-wrap gap-2">
            {pending > 0 && <Badge tone="warning" icon={TriangleAlert}>{t('pendingCount')}: {pending}</Badge>}
            {unsaved.size > 0 && <Badge tone="warning" icon={TriangleAlert}>{t('unsaved')}: {unsaved.size}</Badge>}
            {!blocked && <Badge tone="ok" icon={Check}>{t('transcriptReady')}</Badge>}
          </div>
          <Button variant="approve" disabled={blocked || store.busy} aria-describedby="transcript-status" onClick={() => navigate('draft')}>
            {t('continueDraft')}
            <NextIcon aria-hidden className="size-5" />
          </Button>
        </div>
        <p className="text-sm text-muted">{t(store.mode === 'api' ? 'apiHandoffNotice' : 'handoffNotice')}</p>
      </Card>
    </>
  )
}
