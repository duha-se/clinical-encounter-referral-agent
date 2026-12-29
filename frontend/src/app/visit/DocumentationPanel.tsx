import { Check, FileText, PencilLine, X } from 'lucide-react'
import { useState } from 'react'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import type { Statement } from '../api/types'
import { useText, type TextKey } from '../text'
import { Alert, clock, Field, inputClass } from '../ui'
import type { VisitApi } from './VisitScreen'

export function DocumentationPanel({ ctx, readOnly }: { ctx: VisitApi; readOnly: boolean }) {
  const { t } = useText()
  const enc = ctx.visit.encounter
  const note = enc?.note ?? null
  const phase = ctx.visit.phase
  const [selected, setSelected] = useState<number | null>(null)
  const [editing, setEditing] = useState<{ id: number; text: string } | null>(null)
  const [refused, setRefused] = useState<string[] | null>(null)
  if (!enc) return null

  const statements = note?.sections.flatMap((s) => s.statements) ?? []
  const current = statements.find((s) => s.id === selected) ?? statements[0]
  const evidence = enc.segments.filter((s) => current?.source_ids.includes(s.id))
  const pending = statements.filter((s) => s.kind === 'suggestion' && (s.review_status ?? 'pending') === 'pending').length
  const canDecide = phase === 'note_drafted' && !readOnly
  const canDraft = (phase === 'transcribed' || phase === 'note_rejected') && !readOnly

  const draft = async () => {
    setRefused(null)
    const r = await ctx.run('POST', '/draft')
    if (r && r.ok === false) { ctx.say(null); setRefused(r.reasons ?? []) }
  }

  return (
    <>
      <Card className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-xl font-bold">{t('docTitle')}</h2>
            <p className="text-sm text-muted">{t('docNote')}</p>
          </div>
          {note && <Badge>{t('noteLanguage')}: {String(note.language ?? '').toUpperCase()}</Badge>}
        </div>
        {phase === 'note_approved' || phase === 'referral_ready' || phase === 'completed' ? <Alert tone="success">{t('noteApproved')}</Alert> : null}
        {phase === 'note_rejected' && <Alert tone="warning">{t('noteRejected')}</Alert>}
        {refused && <Alert tone="warning" title={t('draftRefused')}>{refused.length > 0 && <ul className="list-disc ps-5">{refused.map((r) => <li key={r}>{r}</li>)}</ul>}<p>{t('draftRefusedHint')}</p></Alert>}
        {canDraft && <Button data-testid="draft" variant="primary" disabled={ctx.busy} onClick={() => void draft()}><FileText aria-hidden className="size-5" />{t('generateDraft')}</Button>}
        {!note && !canDraft && <p className="text-muted">{t('noDraftYet')}</p>}
      </Card>

      {note && (
        <div className="grid gap-4 lg:grid-cols-[3fr_2fr]">
          <Card className="space-y-4" aria-label={t('docTitle')}>
            {note.sections.map((section) => (
              <div key={section.name} className="space-y-1">
                <h3 className="text-lg font-bold">{t(`section_${section.name}` as TextKey) ?? section.name}</h3>
                <ul className="space-y-1">
                  {section.statements.map((s) => (
                    <StatementRow key={s.id} s={s} selected={s.id === current?.id} onSelect={() => { setSelected(s.id); setEditing(null) }} />
                  ))}
                </ul>
              </div>
            ))}
            {current && canDecide && (editing ? (
              <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); if (editing.text.trim()) void ctx.run('POST', `/statements/${editing.id}`, { text: editing.text.trim() }).then(() => setEditing(null)) }}>
                <Field label={t('editStatement')}><textarea dir="auto" rows={3} maxLength={2000} value={editing.text} onChange={(e) => setEditing({ ...editing, text: e.target.value })} className={`${inputClass} p-3`} autoFocus /></Field>
                <div className="flex gap-2"><Button type="submit" variant="primary" disabled={ctx.busy || !editing.text.trim()}>{t('save')}</Button><Button onClick={() => setEditing(null)}>{t('cancel')}</Button></div>
              </form>
            ) : (
              <div className="flex flex-wrap gap-2">
                {current.kind === 'suggestion' && (
                  <>
                    <Button data-testid="accept" variant="primary" disabled={ctx.busy} onClick={() => void ctx.run('POST', `/statements/${current.id}/decision`, { decision: 'accepted' })}><Check aria-hidden className="size-5" />{t('accept')}</Button>
                    <Button disabled={ctx.busy} onClick={() => void ctx.run('POST', `/statements/${current.id}/decision`, { decision: 'rejected' })}><X aria-hidden className="size-5" />{t('reject')}</Button>
                  </>
                )}
                <Button disabled={ctx.busy} onClick={() => setEditing({ id: current.id, text: current.text })}><PencilLine aria-hidden className="size-5" />{t('editStatement')}</Button>
              </div>
            ))}
          </Card>
          <Card aria-labelledby="evidence-title" className="self-start">
            <h2 id="evidence-title" className="text-xl font-bold">{t('evidence')}</h2>
            <p className="mb-3 text-sm text-muted">{t('evidenceHint')}</p>
            {evidence.length === 0 ? <p className="rounded-xl border border-oat p-3">{t('noEvidence')}</p> : (
              <ul className="divide-y divide-oat rounded-xl border border-oat">
                {evidence.map((s) => (
                  <li key={s.id} className="space-y-2 p-3">
                    <span className="flex flex-wrap gap-2"><Badge>{t(s.speaker === 'doctor' ? 'roleDoctor' : s.speaker === 'patient' ? 'rolePatient' : 'roleUnknown')}</Badge><Badge tone="ok"><bdi dir="ltr">{clock(s.start)}–{clock(s.end)}</bdi></Badge></span>
                    <blockquote dir="auto" className="text-lg">“{s.text}”</blockquote>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>
      )}

      {note && canDecide && (
        <Card className="space-y-3">
          {pending > 0 && <Alert tone="warning">{t('pendingSuggestions')}</Alert>}
          <div className="flex flex-wrap gap-2">
            <Button data-testid="approve-note" variant="approve" disabled={ctx.busy || pending > 0} onClick={() => void ctx.run('POST', '/note/decision', { decision: 'approved' })}><Check aria-hidden className="size-5" />{t('approveNote')}</Button>
            <Button disabled={ctx.busy} onClick={() => void ctx.run('POST', '/note/decision', { decision: 'rejected' })}><X aria-hidden className="size-5" />{t('rejectNote')}</Button>
          </div>
          <p className="text-sm text-muted">{t('neverAutomatic')}</p>
        </Card>
      )}
    </>
  )
}

function StatementRow({ s, selected, onSelect }: { s: Statement; selected: boolean; onSelect: () => void }) {
  const { t } = useText()
  const status = s.kind === 'suggestion'
    ? (s.review_status === 'accepted' ? <Badge tone="ok">{t('statusAccepted')}</Badge> : s.review_status === 'rejected' ? <Badge tone="rejected">{t('statusRejected')}</Badge> : <Badge tone="warning">{t('statusPending')}</Badge>)
    : s.edited ? <Badge>{t('statusEdited')}</Badge> : null
  return (
    <li>
      <button type="button" data-statement={s.id} data-kind={s.kind} data-status={s.review_status ?? ''} aria-pressed={selected} onClick={onSelect} className={`flex w-full flex-wrap items-start justify-between gap-2 rounded-lg border-s-4 p-3 text-start ${selected ? 'border-olive bg-sage-soft/70' : 'border-transparent hover:bg-ivory'}`}>
        <span className="min-w-48 flex-1">
          <span className="block text-sm font-semibold text-muted">{t(`kind_${s.kind}` as TextKey)}</span>
          <span dir="auto" className={`text-lg ${s.review_status === 'rejected' ? 'line-through' : ''}`}>{s.text}</span>
          {s.references?.map((r) => <span key={r} className="block text-sm text-muted">{t('references')}: {r}</span>)}
        </span>
        {status}
      </button>
    </li>
  )
}
