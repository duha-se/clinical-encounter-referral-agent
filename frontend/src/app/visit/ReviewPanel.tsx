import { Check, CircleAlert, Lock, RotateCcw, Save, TriangleAlert, UserRound } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import type { Role, Segment, Voice, Warning } from '../api/types'
import { useText, type TextKey } from '../text'
import { Alert, clock, Field, inputClass } from '../ui'
import type { VisitApi } from './VisitScreen'

const ROLES: Role[] = ['doctor', 'patient', 'unknown']
const roleKey = (r: Role): TextKey => (r === 'doctor' ? 'roleDoctor' : r === 'patient' ? 'rolePatient' : 'roleUnknown')
// the guardrail highlight kinds of transcription/review_flow.py (highlight_kind), as text colours
const MARK: Record<string, string> = {
  check: 'bg-terracotta/15 text-terracotta underline decoration-2', allergy: 'font-bold text-terracotta',
  negation: 'text-violet-800 underline decoration-dotted', value: 'font-bold text-amber-ink',
  medication: 'bg-sky-100 text-sky-900', term: 'text-sky-900', unclear: 'bg-oat',
}

export function ReviewPanel({ ctx, readOnly }: { ctx: VisitApi; readOnly: boolean }) {
  const { t, locale } = useText()
  const tr = ctx.visit.transcript
  const segments = useMemo(() => tr?.segments ?? [], [tr])
  const [selectedId, setSelectedId] = useState(() => (segments.find((s) => s.needs_attention) ?? segments[0])?.id)
  const selected = segments.find((s) => s.id === selectedId) ?? segments[0]
  const percent = new Intl.NumberFormat(locale, { style: 'percent' })

  if (!tr) {  // after the hand-off the visit shows the approved team transcript
    const team = ctx.visit.encounter?.segments ?? []
    return (
      <Card className="space-y-3">
        <h2 className="text-xl font-bold">{t('stepTranscript')}</h2>
        <ol className="divide-y divide-oat rounded-xl border border-oat">
          {team.map((s) => (
            <li key={s.id} className="space-y-1 p-3">
              <span className="flex flex-wrap gap-2 text-sm"><bdi dir="ltr" className="tabular-nums">{clock(s.start)}–{clock(s.end)}</bdi><Badge>{t(roleKey(s.speaker ?? 'unknown'))}</Badge></span>
              <p dir="auto" className="text-lg">{s.text}</p>
            </li>
          ))}
        </ol>
      </Card>
    )
  }

  const next = () => {
    const i = segments.findIndex((s) => s.id === selected?.id)
    const after = [...segments.slice(i + 1), ...segments.slice(0, i)].find((s) => s.needs_attention)
    if (after) setSelectedId(after.id)
  }

  return (
    <>
      {ctx.visit.notes?.length ? <Alert tone="warning" title={t('recordingNotes')}><ul className="list-disc ps-5">{ctx.visit.notes.map((n) => <li key={n}>{n}</li>)}</ul></Alert> : null}
      {tr.speakers && <Voices ctx={ctx} voices={tr.speakers.clusters} close={tr.speakers.close_voices} readOnly={readOnly || tr.approved} />}
      {!tr.speakers?.clusters.length && !readOnly && <Alert>{t('speakersUnavailable')}</Alert>}
      <div className="grid gap-4 lg:grid-cols-[3fr_2fr]">
        <Card aria-labelledby="segments-title">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h2 id="segments-title" className="text-xl font-bold">{t('segmentsTitle')}</h2>
            <Badge tone={tr.summary.reviewed === tr.summary.total ? 'ok' : 'warning'}>{t('reviewedCount')}: {tr.summary.reviewed}/{tr.summary.total}</Badge>
          </div>
          <ol className="max-h-[70vh] divide-y divide-oat overflow-y-auto rounded-xl border border-oat">
            {segments.map((s) => (
              <li key={s.id}>
                <button type="button" data-segment={s.id} data-attention={String(s.needs_attention)} aria-pressed={s.id === selected?.id} onClick={() => setSelectedId(s.id)}
                  className={`block w-full space-y-1.5 border-s-4 p-3 text-start ${s.id === selected?.id ? 'border-olive bg-sage-soft/70' : 'border-transparent hover:bg-ivory'}`}>
                  <span className="flex flex-wrap items-center gap-2 text-sm">
                    <bdi dir="ltr" className="font-semibold tabular-nums">{clock(s.start)}–{clock(s.end)}</bdi>
                    {s.speaker && <Badge tone={s.speaker.needs_decision ? 'warning' : 'neutral'} icon={UserRound}>{t(roleKey(s.speaker.status === 'confirmed' || s.speaker.status === 'corrected' ? s.speaker.role : s.speaker.proposed_role))}</Badge>}
                    {s.confidence !== null && <Badge tone={s.low_confidence ? 'warning' : 'neutral'} icon={s.low_confidence ? TriangleAlert : undefined}>{t(s.low_confidence ? 'lowConfidence' : 'confidence')}: {percent.format(s.confidence)}</Badge>}
                    {s.needs_attention ? <Badge tone="warning" icon={CircleAlert}>{t('needsAttention')}</Badge> : <Badge tone="ok" icon={Check}>{t('reviewed')}</Badge>}
                    {s.corrected && <Badge>{t('corrected')}</Badge>}
                  </span>
                  <Words segment={s} />
                </button>
              </li>
            ))}
          </ol>
        </Card>
        {selected && <Editor key={selected.id + selected.text + String(selected.reviewed)} ctx={ctx} segment={selected} onNext={next} readOnly={readOnly || tr.approved} />}
      </div>
      {!readOnly && !tr.approved && <Approval ctx={ctx} />}
    </>
  )
}

function Words({ segment }: { segment: Segment }) {
  if (!segment.text) return <span className="block text-muted">—</span>
  return (
    <span dir="auto" className="block text-lg leading-relaxed">
      {segment.tokens.map(([word, kind], i) => (
        <span key={i}>{i > 0 && ' '}<span className={kind ? `rounded px-0.5 ${MARK[kind] ?? ''}` : ''}>{word}</span></span>
      ))}
    </span>
  )
}

function Editor({ ctx, segment, onNext, readOnly }: { ctx: VisitApi; segment: Segment; onNext: () => void; readOnly: boolean }) {
  const { t } = useText()
  const [text, setText] = useState(segment.text)
  const [verified, setVerified] = useState(false)
  const [role, setRole] = useState<Role>(segment.speaker ? (['confirmed', 'corrected'].includes(segment.speaker.status) ? segment.speaker.role : segment.speaker.proposed_role) : 'unknown')
  const dirty = text.trim() !== segment.text
  const open = segment.warnings.filter((w) => w.status === 'open')
  const decided = segment.warnings.filter((w) => w.status !== 'open')
  useEffect(() => { document.getElementById('segment-editor-title')?.focus() }, [])

  const act = (action: string, body: object) => ctx.run('POST', `/review/${action}`, { segment_id: segment.id, ...body })
  const save = async () => {
    const r = await act('save', { text, verified })
    if (r?.feedback?.code === 'saved') onNext()
  }

  return (
    <Card id="segment-editor" aria-labelledby="segment-editor-title" className="space-y-4 self-start">
      <h2 id="segment-editor-title" tabIndex={-1} className="text-xl font-bold">
        {t('selectedSegment')} <bdi dir="ltr" className="tabular-nums">{clock(segment.start)}–{clock(segment.end)}</bdi>
      </h2>
      <audio key={segment.id} controls preload="none" src={`/api/visits/${ctx.visit.id}/segments/${segment.id}/audio`} className="w-full" aria-label={t('segmentAudio')} />

      {segment.speaker && (
        <div className="space-y-2 rounded-xl border border-oat p-3">
          <p className="font-bold">{t('speaker')}</p>
          <p className="text-sm text-muted">{segment.speaker.status_text}</p>
          {segment.speaker.overlap_hint && <Alert tone="warning">{t('overlapHint')}</Alert>}
          {!readOnly && (
            <div className="flex flex-wrap items-end gap-2">
              <div role="radiogroup" aria-label={t('speaker')} className="flex flex-wrap gap-1 rounded-lg bg-ivory p-1">
                {ROLES.map((r) => (
                  <button key={r} type="button" role="radio" aria-checked={role === r} onClick={() => setRole(r)}
                    className={`min-h-11 rounded-lg px-3 font-semibold ${role === r ? 'bg-olive text-white' : 'hover:bg-oat/40'}`}>{t(roleKey(r))}</button>
                ))}
              </div>
              <Button data-testid="segment-speaker" disabled={ctx.busy} variant={segment.speaker.needs_decision ? 'primary' : 'secondary'} onClick={() => void act('segment_speaker', { role })}>{t('saveSpeaker')}</Button>
            </div>
          )}
        </div>
      )}

      <Field label={t('segmentText')}>
        <textarea data-testid="segment-text" dir="auto" rows={4} maxLength={4000} readOnly={readOnly} value={text} onChange={(e) => setText(e.target.value)} className={`${inputClass} p-3 text-lg`} />
      </Field>
      {segment.corrected && <p className="text-sm text-muted">{t('originalText')}: <span dir="auto">{segment.original_text}</span></p>}

      <div className="space-y-2">
        <p className="font-bold" data-open-warnings={open.length}>{t('warningsTitle')}</p>
        {open.length === 0 ? <p className="text-sm text-olive-dark">{t('noWarnings')}</p> : open.map((w) => (
          <WarningCard key={w.id} warning={w} readOnly={readOnly} busy={ctx.busy} dirty={dirty} corrected={segment.corrected}
            onAction={(action, extra) => void act(action, { warning_id: w.id, ...extra })} onNotSpeech={() => void act('not_speech', {})} />
        ))}
        {decided.length > 0 && <p className="text-sm text-muted">{t('decided')}: {decided.map((w) => w.title).join(' · ')}</p>}
      </div>

      {!readOnly && (
        <>
          <label className="flex min-h-11 items-start gap-3 rounded-lg border border-oat p-3">
            <input data-testid="verified" type="checkbox" checked={verified} onChange={(e) => setVerified(e.target.checked)} className="mt-1 size-5 shrink-0 accent-olive" />
            <span className="font-semibold">{t('verifiedCheck')}</span>
          </label>
          {dirty && <p className="text-sm font-semibold text-amber-ink">{t('unsaved')}</p>}
          <div className="flex flex-wrap gap-2">
            <Button data-testid="save-next" variant="primary" disabled={ctx.busy || (!text.trim() && !!segment.text)} onClick={() => void save()}><Save aria-hidden className="size-5" />{t('saveNext')}</Button>
            <Button disabled={ctx.busy || !(segment.corrected || dirty)} onClick={() => { setText(segment.original_text); if (segment.corrected) void act('reset', {}) }}><RotateCcw aria-hidden className="size-5" />{t('resetText')}</Button>
          </div>
        </>
      )}
    </Card>
  )
}

function WarningCard({ warning: w, readOnly, busy, dirty, corrected, onAction, onNotSpeech }: {
  warning: Warning; readOnly: boolean; busy: boolean; dirty: boolean; corrected: boolean
  onAction: (action: string, extra?: object) => void; onNotSpeech: () => void
}) {
  const { t } = useText()
  const [dismissing, setDismissing] = useState(false)
  const [reason, setReason] = useState('')
  const noVoice = ['no_voice', 'repeat', 'no_time'].includes(w.kind)
  return (
    <div data-warning={w.id} className={`space-y-2 rounded-xl border p-3 ${w.severity === 'critical' ? 'border-terracotta/50 bg-amber-soft' : 'border-amber-line bg-amber-soft/60'}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="font-bold">{w.title}</p>
        <Badge tone={w.severity === 'critical' ? 'rejected' : 'warning'}>{t(`severity_${w.severity}` as TextKey)}</Badge>
      </div>
      {w.text && <p className="text-sm">“<span dir="auto">{w.text}</span>” — {w.explanation}</p>}
      {w.suggestion && <p className="text-sm font-semibold">{t('suggestion')}: <span dir="auto" className="line-through">{w.suggestion.from}</span> → <span dir="auto">{w.suggestion.to}</span></p>}
      {!readOnly && (
        <div className="flex flex-wrap gap-2">
          {noVoice ? (
            <><Button variant="primary" disabled={busy} onClick={onNotSpeech}>{t('notSpeech')}</Button><Button disabled={busy} onClick={() => onAction('keep')}>{t('keepAsHeard')}</Button></>
          ) : w.suggestion ? (
            <><Button variant="primary" disabled={busy || dirty} onClick={() => onAction('apply', { index: 0 })}>{t('apply')}</Button><Button disabled={busy} onClick={() => onAction('keep')}>{t('keepAsHeard')}</Button></>
          ) : (
            <><Button variant="primary" disabled={busy} onClick={() => onAction('keep')}>{t('confirmItem')}</Button>{corrected && <Button disabled={busy} onClick={() => onAction('fixed')}>{t('markFixed')}</Button>}</>
          )}
          {!w.blocking && !dismissing && <Button disabled={busy} onClick={() => setDismissing(true)}>{t('dismiss')}</Button>}
        </div>
      )}
      {dismissing && (
        <div className="flex flex-wrap items-end gap-2">
          <div className="min-w-48 flex-1"><Field label={t('dismissReason')}><input value={reason} maxLength={300} onChange={(e) => setReason(e.target.value)} className={inputClass} /></Field></div>
          <Button disabled={busy || reason.trim().length < 3} onClick={() => onAction('dismiss', { reason })}>{t('dismiss')}</Button>
        </div>
      )}
    </div>
  )
}

function Voices({ ctx, voices, close, readOnly }: { ctx: VisitApi; voices: Voice[]; close: boolean; readOnly: boolean }) {
  const { t } = useText()
  const [choice, setChoice] = useState<Record<string, Role>>({})
  if (!voices.length) return null
  return (
    <Card aria-labelledby="voices-title" className="space-y-3">
      <h2 id="voices-title" className="text-xl font-bold">{t('voicesTitle')}</h2>
      <p className="text-sm text-muted">{t('voicesNote')}</p>
      {close && <Alert tone="warning">{t('closeVoices')}</Alert>}
      <div className="grid gap-3 md:grid-cols-2">
        {voices.map((v) => {
          const role = choice[v.id] ?? (v.role_status !== 'proposed' ? v.role : v.proposed_role)
          return (
            <div key={v.id} className="space-y-2 rounded-xl border border-oat p-3" data-voice={v.id}>
              <p className="flex flex-wrap items-center gap-2 font-semibold">
                {t('voice')} <bdi dir="ltr">{v.id}</bdi> · <bdi dir="ltr" className="tabular-nums">{clock(v.seconds)}</bdi>
                {v.proposed_role !== 'unknown' && <Badge>{t('proposed')}: {t(roleKey(v.proposed_role))}</Badge>}
                {v.pending > 0 && <Badge tone="warning">{v.pending} · {t('voicePending')}</Badge>}
              </p>
              {v.sample_segment && <audio controls preload="none" src={`/api/visits/${ctx.visit.id}/segments/${v.sample_segment}/audio`} className="w-full" aria-label={`${t('voice')} ${v.id}`} />}
              {!readOnly && (
                <div className="flex flex-wrap items-end gap-2">
                  <div role="radiogroup" aria-label={`${t('voice')} ${v.id}`} className="flex flex-wrap gap-1 rounded-lg bg-ivory p-1">
                    {ROLES.map((r) => (
                      <button key={r} type="button" role="radio" aria-checked={role === r} onClick={() => setChoice({ ...choice, [v.id]: r })}
                        className={`min-h-11 rounded-lg px-3 font-semibold ${role === r ? 'bg-olive text-white' : 'hover:bg-oat/40'}`}>{t(roleKey(r))}</button>
                    ))}
                  </div>
                  <Button data-testid="voice-apply" variant={v.pending ? 'primary' : 'secondary'} disabled={ctx.busy || !role} onClick={() => void ctx.run('POST', '/review/voice_role', { cluster_id: v.id, role })}>{t('applyVoice')}</Button>
                </div>
              )}
            </div>
          )
        })}
      </div>
    </Card>
  )
}

function Approval({ ctx }: { ctx: VisitApi }) {
  const { t } = useText()
  const [attested, setAttested] = useState(false)
  const blockers = ctx.visit.blockers ?? []
  return (
    <Card className="space-y-3">
      {blockers.length ? (
        <Alert tone="warning" title={t('approvalBlocked')}><ul className="list-disc ps-5">{blockers.map((b) => <li key={b.code}>{b.text}</li>)}</ul></Alert>
      ) : <Alert tone="success">{t('readyToApprove')}</Alert>}
      <label className="flex min-h-11 items-start gap-3">
        <input data-testid="attest" type="checkbox" checked={attested} disabled={blockers.length > 0} onChange={(e) => setAttested(e.target.checked)} className="mt-1 size-5 shrink-0 accent-olive" />
        <span className="font-semibold">{t('attest')}</span>
      </label>
      <Button data-testid="approve-transcript" variant="approve" disabled={ctx.busy || blockers.length > 0 || !attested} onClick={() => void ctx.run('POST', '/approve-transcript', { attested })}>
        {blockers.length ? <Lock aria-hidden className="size-5" /> : <Check aria-hidden className="size-5" />}{t('approveTranscript')}
      </Button>
    </Card>
  )
}
