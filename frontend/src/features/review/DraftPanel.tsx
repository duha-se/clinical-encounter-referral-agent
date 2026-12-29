import { Check, ClipboardList, FileSearch, FileText, PencilLine, TriangleAlert, X } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import type { SectionName } from '../../domain/types'
import { useI18n } from '../../i18n/I18nProvider'
import { StatementItem } from './StatementItem'
import type { ReviewState } from './useReviewState'

const groups: { key: 'symptoms' | 'observations' | 'plan'; names: SectionName[]; icon: typeof FileText }[] = [
  { key: 'symptoms', names: ['chief_complaint', 'history', 'medications', 'other'], icon: FileText },
  { key: 'observations', names: ['assessment'], icon: PencilLine },
  { key: 'plan', names: ['plan'], icon: ClipboardList },
]

export function DraftPanel({ review }: { review: ReviewState }) {
  const { t, lang } = useI18n()
  const { sections, select, busy } = review
  const selected = review.selected!
  const [editing, setEditing] = useState<{ id: number; text: string } | null>(null)

  const grouped = groups
    .map((group) => ({
      ...group,
      statements: sections.filter((s) => group.names.includes(s.name)).flatMap((s) => s.statements),
    }))
    .filter((group) => group.statements.length > 0)
  const suggestion = sections.flatMap((s) => s.statements).find((s) => s.kind === 'suggestion')
  const pending = suggestion !== undefined && (suggestion.review_status ?? 'pending') === 'pending'
  const isSuggestion = selected.kind === 'suggestion'

  const choose = (id: number) => {
    setEditing(null)
    select(id)
  }
  const save = async (event: FormEvent) => {
    event.preventDefault()
    if (!editing?.text.trim()) return
    if (editing.text !== selected.text) await review.edit(editing.id, editing.text.trim())
    setEditing(null)
  }
  const reviewSuggestion = () => {
    if (!suggestion) return
    choose(suggestion.id)
    document.getElementById(`statement-${suggestion.id}`)?.focus()
  }

  return (
    <Card aria-labelledby="draft-title" className="space-y-4">
      <h2 id="draft-title" className="text-xl font-bold">{t('draftPanel')}</h2>
      {lang === 'ar' && review.mode === 'demo' && <p className="rounded-lg bg-ivory p-3 text-sm">{t('arabicSample')}</p>}

      <div role="group" aria-label={t('jumpTo')} className="flex flex-wrap gap-1 rounded-xl bg-ivory p-1">
        {grouped.map((group) => {
          const active = group.statements.some((s) => s.id === selected.id)
          return (
            <button
              key={group.key}
              type="button"
              aria-pressed={active}
              onClick={() => choose(group.statements[0].id)}
              className={`min-h-11 flex-1 rounded-lg px-3 font-semibold ${active ? 'bg-olive text-white' : 'hover:bg-oat/40'}`}
            >
              {t(group.key)}
            </button>
          )
        })}
      </div>

      <div className="divide-y divide-oat rounded-xl border border-oat p-2">
        {grouped.map(({ key, icon: Icon, statements }) => (
          <div key={key} className="py-2">
            <h3 className="flex items-center gap-2 px-3 text-lg font-bold">
              <Icon aria-hidden className="size-5" />
              {t(key)}
            </h3>
            <ul>
              {statements.map((s) => (
                <StatementItem key={s.id} statement={s} selected={s.id === selected.id} onSelect={() => choose(s.id)} />
              ))}
            </ul>
          </div>
        ))}
      </div>

      {suggestion && (
        <p
          role="status"
          className={`flex items-start gap-3 rounded-xl border p-3 font-semibold ${pending ? 'border-amber-line bg-amber-soft text-amber-ink' : 'border-sage bg-sage-soft text-olive-dark'}`}
        >
          {pending ? <TriangleAlert aria-hidden className="mt-1 size-5 shrink-0" /> : <Check aria-hidden className="mt-1 size-5 shrink-0" />}
          {t(pending ? 'pendingWarning' : 'resolved')}
        </p>
      )}

      {editing ? (
        <form onSubmit={save} className="space-y-3">
          <label className="block font-semibold">
            {t('editLabel')}
            <textarea
              autoFocus
              dir="auto"
              rows={3}
              maxLength={2000}
              value={editing.text}
              onChange={(e) => setEditing({ ...editing, text: e.target.value })}
              className="mt-1 block w-full rounded-lg border border-muted bg-white p-3 text-lg font-normal"
            />
          </label>
          <div className="flex flex-wrap gap-3">
            <Button type="submit" variant="primary" disabled={!editing.text.trim() || busy}>{t('save')}</Button>
            <Button onClick={() => setEditing(null)}>{t('cancel')}</Button>
          </div>
        </form>
      ) : (
        <div className="flex flex-wrap gap-3">
          {isSuggestion ? (
            <>
              <Button variant="primary" disabled={busy} onClick={() => void review.decide(selected.id, 'accepted')}>
                <Check aria-hidden className="size-5" />
                {t('accept')}
              </Button>
              <Button disabled={busy} onClick={() => void review.decide(selected.id, 'rejected')}>
                <X aria-hidden className="size-5" />
                {t('reject')}
              </Button>
              <p className="w-full text-sm text-muted">{t('editSuggestionHint')}</p>
            </>
          ) : (
            <>
              {suggestion && (
                <Button variant="primary" onClick={reviewSuggestion}>
                  <FileSearch aria-hidden className="size-5" />
                  {t('review')}
                </Button>
              )}
              <Button onClick={() => setEditing({ id: selected.id, text: selected.text })}>
                <PencilLine aria-hidden className="size-5" />
                {t('edit')}
              </Button>
            </>
          )}
        </div>
      )}
    </Card>
  )
}
