import { Check, Save, Undo2, VolumeX } from 'lucide-react'
import type { FormEvent } from 'react'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { segmentLabel } from '../../domain/transcript'
import type { Segment, Speaker } from '../../domain/types'
import { useI18n } from '../../i18n/I18nProvider'
import { useDemoStore } from '../demo/DemoStore'

export function SegmentEditor({ segment }: { segment: Segment }) {
  const { t } = useI18n()
  const { drafts, setDraft, changeSegment } = useDemoStore()
  const speaker = segment.speaker ?? 'unknown'
  const draft = drafts[segment.id] ?? { text: segment.text, speaker }
  const dirty = segment.id in drafts
  const empty = !draft.text.trim()

  const update = (next: typeof draft) =>
    setDraft(segment.id, next.text === segment.text && next.speaker === speaker ? null : next)

  const commit = (confirm: boolean) => {
    if (empty) return
    const text = draft.text.trim()
    const edited = text !== segment.text
    changeSegment(segment.id, {
      speaker: draft.speaker,
      ...(edited && { text }),
      ...((edited || confirm) && { corrected: true }),
    })
    setDraft(segment.id, null)
  }
  const save = (event: FormEvent) => {
    event.preventDefault()
    commit(false)
  }

  return (
    <Card id="segment-editor" aria-labelledby="editor-title" className="self-start">
      <h2 id="editor-title" tabIndex={-1} className="text-xl font-bold">
        {t('editorTitle')} <bdi dir="ltr">{segmentLabel(segment.id)}</bdi>
      </h2>
      <p className="my-3 flex items-center gap-2 rounded-lg bg-ivory p-3 text-sm">
        <VolumeX aria-hidden className="size-5 shrink-0" />
        {t('noAudio')}
      </p>
      <form onSubmit={save} className="space-y-4">
        <label className="block font-semibold">
          {t('segmentText')}
          <textarea
            dir="auto"
            rows={4}
            maxLength={4000}
            value={draft.text}
            onChange={(e) => update({ ...draft, text: e.target.value })}
            className="mt-1 block w-full rounded-lg border border-muted bg-white p-3 text-lg font-normal"
          />
        </label>
        <label className="block font-semibold">
          {t('speaker')}
          <select
            value={draft.speaker}
            onChange={(e) => update({ ...draft, speaker: e.target.value as Speaker })}
            className="mt-1 block min-h-11 w-full rounded-lg border border-muted bg-white px-3 font-normal"
          >
            {(['doctor', 'patient', 'unknown'] as const).map((role) => (
              <option key={role} value={role}>{t(role)}</option>
            ))}
          </select>
        </label>
        <div className="flex flex-wrap gap-3">
          <Button variant="primary" disabled={empty} onClick={() => commit(true)}>
            <Check aria-hidden className="size-5" />
            {t('confirmSegment')}
          </Button>
          <Button type="submit" disabled={!dirty || empty}>
            <Save aria-hidden className="size-5" />
            {t('saveChanges')}
          </Button>
          <Button disabled={!dirty} onClick={() => setDraft(segment.id, null)}>
            <Undo2 aria-hidden className="size-5" />
            {t('discard')}
          </Button>
        </div>
      </form>
    </Card>
  )
}
