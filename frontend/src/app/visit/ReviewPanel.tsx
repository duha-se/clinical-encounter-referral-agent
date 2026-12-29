import { Check, CircleAlert, CloudCheck, CloudUpload, Lock, Play, RotateCcw, TriangleAlert } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import type { Role, Segment, Voice, Warning } from '../api/types'
import { useText, type TextKey } from '../text'
import { Alert, clock, Field, inputClass } from '../ui'
import type { VisitApi } from './VisitScreen'

const ROLES: Role[] = ['doctor', 'patient', 'unknown']
const VERIFIED = ['confirmed', 'corrected']
const roleKey = (r: Role): TextKey => (r === 'doctor' ? 'roleDoctor' : r === 'patient' ? 'rolePatient' : 'roleUnknown')
// the guardrail highlight kinds of transcription/review_flow.py (highlight_kind): colour plus underline or weight,
// so that no kind is told by colour alone
const MARK: Record<string, string> = {
  check: 'bg-terracotta/15 text-terracotta underline decoration-2', allergy: 'font-bold text-terracotta underline decoration-wavy',
  negation: 'text-violet-800 underline decoration-dotted decoration-2', value: 'font-bold text-amber-ink',
  medication: 'bg-sky-100 text-sky-900', term: 'text-sky-900 underline decoration-sky-300', unclear: 'bg-oat',
}
const LEGEND: [string, TextKey][] = [['check', 'markCheck'], ['allergy', 'markAllergy'], ['negation', 'markNegation'],
  ['value', 'markValue'], ['medication', 'markMedication'], ['term', 'markTerm'], ['unclear', 'markUnclear']]
const MAX_PARAGRAPH = 6  // consecutive segments of one speaker shown as one paragraph (presentation only)

const shownRole = (s: Segment): Role | null => (s.speaker ? (VERIFIED.includes(s.speaker.status) ? s.speaker.role : s.speaker.proposed_role) : null)
const speakerOpen = (s: Segment) => !!s.speaker && !!s.text.trim() && !VERIFIED.includes(s.speaker.status)
const requiredOpen = (s: Segment) => s.warnings.filter((w) => w.blocking && w.status === 'open').length
/** Something the clinician must look at closely: an open item, a speaker to choose, or uncertain recognition. */
const flagged = (s: Segment) => s.warnings.some((w) => w.status === 'open') || !!s.speaker?.needs_decision || s.low_confidence
/** What still needs the clinician's individual decision: a mandatory safety item or an unresolved speaker. */
const open = (s: Segment) => requiredOpen(s) > 0 || speakerOpen(s)
const norm = (x: string) => x.split(/\s+/).filter(Boolean).join(' ')

type Paragraph = { id: string; role: Role | null; segments: Segment[] }
type Filter = 'all' | 'flagged' | 'open'

/** Consecutive segments with the same (shown) speaker. The segments, their ids and times are unchanged. */
export function paragraphs(segments: Segment[]): Paragraph[] {
  const out: Paragraph[] = []
  for (const s of segments) {
    const role = shownRole(s), last = out[out.length - 1]
    if (last && last.role === role && last.segments.length < MAX_PARAGRAPH) last.segments.push(s)
    else out.push({ id: s.id, role, segments: [s] })
  }
  return out
}

export function ReviewPanel({ ctx, readOnly }: { ctx: VisitApi; readOnly: boolean }) {
  const { t } = useText()
  const tr = ctx.visit.transcript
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
  return <Conversation ctx={ctx} readOnly={readOnly || tr.approved} approving={!readOnly && !tr.approved} />
}

/** The whole recording, fetched once into memory so that every position can be played (the API sends no ranges). */
function usePlayable(url: string) {
  const [src, setSrc] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let gone = false, made = ''
    fetch(url, { credentials: 'same-origin' })
      .then((r) => (r.ok ? r.blob() : Promise.reject(new Error(String(r.status)))))
      .then((b) => { if (!gone) { made = URL.createObjectURL(b); setSrc(made) } })
      .catch(() => { if (!gone) setFailed(true) })
    return () => { gone = true; if (made) URL.revokeObjectURL(made) }
  }, [url])
  return { src, failed }
}

function Conversation({ ctx, readOnly, approving }: { ctx: VisitApi; readOnly: boolean; approving: boolean }) {
  const { t, locale } = useText()
  const tr = ctx.visit.transcript!
  const segments = tr.segments
  const groups = useMemo(() => paragraphs(segments), [segments])
  const [filter, setFilter] = useState<Filter>('all')
  const [active, setActive] = useState<string | null>(null)
  const [follow, setFollow] = useState(true)
  const [time, setTime] = useState(0)
  const [playing, setPlaying] = useState(false)
  const audio = useRef<HTMLAudioElement>(null)
  const { src, failed } = usePlayable(`/api/visits/${ctx.visit.id}/audio`)

  // ---------------------------------------------------------------- autosave of the wording (never a confirmation)
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const [saving, setSaving] = useState(false)
  const [saveFailed, setSaveFailed] = useState(false)
  const draftsRef = useRef<Record<string, string>>({})
  const segmentsRef = useRef(segments)
  segmentsRef.current = segments
  const timers = useRef<Record<string, number>>({})
  const queue = useRef<Promise<void>>(Promise.resolve())
  const run = ctx.run
  const version = useRef(tr.version)  // the transcript version this screen shows (sent with the approval)
  version.current = tr.version

  const drop = useCallback((id: string) => {
    delete draftsRef.current[id]
    setDrafts({ ...draftsRef.current })
  }, [])
  const persist = useCallback((id: string) => {
    window.clearTimeout(timers.current[id])
    queue.current = queue.current.then(async () => {
      const value = draftsRef.current[id]
      const seg = segmentsRef.current.find((s) => s.id === id)
      if (value === undefined || !seg) return
      if (norm(value) === seg.text) { drop(id); return }
      setSaving(true)
      const r = await run('POST', '/review/edit', { segment_id: id, text: value }, undefined, true)
      setSaving(false)
      if (r?.visit.transcript) version.current = r.visit.transcript.version
      const stored = r?.visit.transcript?.segments.find((s) => s.id === id)?.text
      setSaveFailed(!r || !!r.feedback)  // a refusal (for example empty text) is shown by the visit screen
      if (stored !== undefined && draftsRef.current[id] !== undefined && norm(draftsRef.current[id]) === stored) drop(id)
    })
    return queue.current
  }, [run, drop])
  const edit = (id: string, value: string) => {
    draftsRef.current[id] = value
    setDrafts({ ...draftsRef.current })
    window.clearTimeout(timers.current[id])
    timers.current[id] = window.setTimeout(() => void persist(id), 1200)
  }
  /** Every decision is taken on the stored wording: unsaved edits are saved first. */
  const flush = async () => {
    for (const id of Object.keys(draftsRef.current)) void persist(id)
    await queue.current
  }
  const act = async (action: string, body: object) => {
    await flush()
    return ctx.run('POST', `/review/${action}`, body)
  }
  useEffect(() => () => Object.values(timers.current).forEach((x) => window.clearTimeout(x)), [])
  const pending = Object.keys(drafts).length
  const saveState = saving ? 'saving' : saveFailed ? 'failed' : pending ? 'pending' : 'saved'

  // ---------------------------------------------------------------- one player for the whole recording
  const now = segments.find((s) => s.start <= time && time < s.end)?.id ?? null
  const seek = (s: Segment, play: boolean) => {
    const a = audio.current
    if (!a || !src) return
    a.currentTime = s.start
    setTime(s.start)
    if (play) void a.play().catch(() => undefined)
  }
  useEffect(() => {
    if (!follow || !playing || !now || document.activeElement instanceof HTMLTextAreaElement) return
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
    document.querySelector(`[data-segment="${now}"]`)?.scrollIntoView?.({ block: 'center', behavior: reduce ? 'auto' : 'smooth' })
  }, [now, follow, playing])

  // ---------------------------------------------------------------- filter and progress
  const count = { all: segments.length, flagged: segments.filter(flagged).length, open: segments.filter(open).length }
  const test = filter === 'flagged' ? flagged : filter === 'open' ? open : () => true
  const shown = groups.filter((g) => g.segments.some(test))
  return (
    <>
      {ctx.visit.notes?.length ? <Alert tone="warning" title={t('recordingNotes')}><ul className="list-disc ps-5">{ctx.visit.notes.map((n) => <li key={n}>{n}</li>)}</ul></Alert> : null}
      {tr.speakers && <Voices ctx={ctx} voices={tr.speakers.clusters} close={tr.speakers.close_voices} readOnly={readOnly} />}
      {!tr.speakers?.clusters.length && !readOnly && <Alert>{t('speakersUnavailable')}</Alert>}

      <Card aria-labelledby="segments-title" className="space-y-3 !p-0">
        <div className="sticky top-0 z-10 space-y-2 rounded-t-2xl border-b border-oat bg-white/95 p-3 backdrop-blur" data-testid="review-bar">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <h2 id="segments-title" className="text-xl font-bold">{t('segmentsTitle')}</h2>
            <Badge tone={count.open ? 'warning' : 'ok'} icon={count.open ? CircleAlert : Check}>{t('toDecideCount')}: <bdi dir="ltr" className="tabular-nums">{count.open}</bdi></Badge>
            {!readOnly && <SaveStatus state={saveState} />}
          </div>
          {failed ? <p className="text-sm text-amber-ink">{t('audioUnavailable')}</p> : (
            <div className="flex flex-wrap items-center gap-2">
              <audio ref={audio} data-testid="player" controls preload="auto" src={src ?? undefined} aria-label={t('fullRecording')} className="h-10 min-w-0 flex-1 basis-64"
                onTimeUpdate={(e) => setTime(e.currentTarget.currentTime)} onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} onEnded={() => setPlaying(false)} />
              <label className="flex min-h-11 items-center gap-2 text-sm font-semibold">
                <input data-testid="follow" type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} className="size-5 accent-olive" />{t('followPlayback')}
              </label>
            </div>
          )}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div role="radiogroup" aria-label={t('showFilter')} className="flex flex-wrap gap-1 rounded-lg bg-ivory p-1 text-sm">
              {(['all', 'flagged', 'open'] as const).map((f) => (
                <button key={f} type="button" role="radio" aria-checked={filter === f} data-testid={`filter-${f}`} onClick={() => setFilter(f)}
                  className={`min-h-9 rounded-md px-3 font-semibold ${filter === f ? 'bg-olive text-white' : 'hover:bg-oat/40'}`}>
                  {t(f === 'all' ? 'filterAll' : f === 'flagged' ? 'filterFlagged' : 'filterOpen')} <bdi dir="ltr" className="tabular-nums">({count[f]})</bdi>
                </button>
              ))}
            </div>
            <details className="text-sm">
              <summary className="min-h-9 cursor-pointer py-1 font-semibold">{t('legend')}</summary>
              <ul className="mt-1 flex flex-wrap gap-2">
                {LEGEND.map(([kind, key]) => <li key={kind}><span className={`rounded px-1 ${MARK[kind]}`}>{t(key)}</span></li>)}
                <li><span className="rounded border-b-2 border-dashed border-amber-ink px-1">{t('lowConfidence')}</span></li>
              </ul>
            </details>
          </div>
        </div>

        <div className="space-y-2 px-3 pb-3">
          {!readOnly && <p className="text-sm text-muted">{t('conversationHint')}</p>}
          {shown.length === 0 && <p className="rounded-xl border border-oat p-4 text-center text-muted" data-testid="nothing-shown">{t('nothingToShow')}</p>}
          {shown.map((g) => (
            <ParagraphView key={g.id} ctx={ctx} group={g} readOnly={readOnly} active={active} now={now} drafts={drafts} locale={locale}
              onSelect={(s) => { setActive(s.id); seek(s, false) }} onPlay={(s) => seek(s, true)}
              onEdit={edit} onLeave={(id) => void persist(id)} onClose={(id) => { void persist(id); setActive(null) }}
              act={act}
              onReset={(s) => { drop(s.id); if (s.corrected) void act('reset', { segment_id: s.id }) }} />
          ))}
        </div>
      </Card>
      {approving && <Approval ctx={ctx} flush={flush} version={() => version.current} onShowOpen={() => { setFilter('open'); document.getElementById('segments-title')?.scrollIntoView?.({ block: 'start' }) }} />}
    </>
  )
}

function SaveStatus({ state }: { state: 'saving' | 'failed' | 'pending' | 'saved' }) {
  const { t } = useText()
  const [Icon, key, tone] = state === 'saving' ? [CloudUpload, 'saving', 'text-muted'] as const
    : state === 'failed' ? [TriangleAlert, 'saveFailed', 'text-terracotta'] as const
      : state === 'pending' ? [CloudUpload, 'unsaved', 'text-amber-ink'] as const : [CloudCheck, 'allSaved', 'text-olive-dark'] as const
  return <span role="status" data-testid="save-status" data-state={state} className={`inline-flex items-center gap-1 text-sm font-semibold ${tone}`}><Icon aria-hidden className="size-4" />{t(key)}</span>
}

function ParagraphView({ ctx, group: g, readOnly, active, now, drafts, locale, onSelect, onPlay, onEdit, onLeave, onClose, onReset, act }: {
  ctx: VisitApi; group: Paragraph; readOnly: boolean; active: string | null; now: string | null; drafts: Record<string, string>; locale: string
  onSelect: (s: Segment) => void; onPlay: (s: Segment) => void; onEdit: (id: string, v: string) => void; onLeave: (id: string) => void
  onClose: (id: string) => void; onReset: (s: Segment) => void; act: (action: string, body: object) => Promise<unknown>
}) {
  const { t } = useText()
  const first = g.segments[0], last = g.segments[g.segments.length - 1]
  const required = g.segments.reduce((n, s) => n + requiredOpen(s), 0)
  const unsaved = g.segments.some((s) => drafts[s.id] !== undefined)
  const toChoose = g.segments.some(speakerOpen)
  const spoken = g.segments.filter((s) => s.speaker && s.text.trim())
  const selected = g.segments.find((s) => s.id === active)
  const percent = new Intl.NumberFormat(locale, { style: 'percent' })
  const low = g.segments.filter((s) => s.low_confidence && s.confidence !== null)

  return (
    <article data-group={g.id} data-attention={String(g.segments.some(open))} aria-label={`${g.role ? t(roleKey(g.role)) : t('speaker')} ${clock(first.start)}`}
      className={`space-y-2 rounded-xl border p-3 ${g.segments.some(open) ? 'border-amber-line/70 bg-ivory/60' : 'border-oat bg-white'}`}>
      <header className="flex flex-wrap items-center gap-2">
        {spoken.length > 0 && !readOnly
          ? <RoleChoice label={t('speaker')} value={g.role} decided={!toChoose} testid="group-speaker" disabled={ctx.busy}
              onChoose={(role) => void act('segment_speaker', { segment_ids: spoken.map((s) => s.id), role })} />
          : g.role && <Badge>{t(roleKey(g.role))}</Badge>}
        {toChoose && !readOnly && <Badge tone="warning">{t('chooseSpeaker')}</Badge>}
        <button type="button" onClick={() => onPlay(first)} aria-label={`${t('playFrom')} ${clock(first.start)}`}
          className="inline-flex min-h-9 items-center gap-1 rounded-md px-2 text-sm font-semibold tabular-nums hover:bg-oat/40">
          <Play aria-hidden className="size-4" /><bdi dir="ltr">{clock(first.start)}–{clock(last.end)}</bdi>
        </button>
        {required > 0 && <Badge tone="warning" icon={CircleAlert}>{required} · {t('toDecide')}</Badge>}
        {low.length > 0 && <Badge tone="warning" icon={TriangleAlert}>{t('lowConfidence')}: {low.map((s) => percent.format(s.confidence!)).join(' · ')}</Badge>}
      </header>
      {required > 0 && !readOnly && <p className="text-sm text-amber-ink">{t('decideFirst')}</p>}
      {unsaved && !readOnly && <p className="sr-only">{t('unsaved')}</p>}

      <div dir="auto" className="text-lg leading-loose">
        {g.segments.map((s) => s.id === active && !readOnly
          ? <textarea key={s.id} data-testid="segment-text" data-for={s.id} dir="auto" autoFocus aria-label={`${t('segmentText')} ${clock(s.start)}`} maxLength={4000}
              rows={Math.max(2, Math.ceil((drafts[s.id] ?? s.text).length / 70))} value={drafts[s.id] ?? s.text}
              onChange={(e) => onEdit(s.id, e.target.value)} onBlur={() => onLeave(s.id)} onKeyDown={(e) => { if (e.key === 'Escape') onClose(s.id) }}
              className={`${inputClass} my-1 block p-2 text-lg [field-sizing:content]`} />
          : <SegmentText key={s.id} segment={s} draft={drafts[s.id]} playing={s.id === now} selected={s.id === active} onSelect={() => onSelect(s)} />)}
      </div>

      {selected && <Details ctx={ctx} segment={selected} readOnly={readOnly} dirty={drafts[selected.id] !== undefined} act={act} onReset={() => onReset(selected)} single={spoken.length > 1} />}
    </article>
  )
}

function SegmentText({ segment: s, draft, playing, selected, onSelect }: { segment: Segment; draft?: string; playing: boolean; selected: boolean; onSelect: () => void }) {
  const { t } = useText()
  const key = (e: KeyboardEvent) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelect() } }
  const attention = s.warnings.some((w) => w.status === 'open')
  return (
    <>
      <span role="button" tabIndex={0} data-segment={s.id} data-attention={String(s.needs_attention)} aria-current={playing ? 'time' : undefined} aria-pressed={selected}
        onClick={onSelect} onKeyDown={key}
        className={`cursor-pointer rounded px-0.5 outline-offset-2 transition-colors ${playing ? 'bg-sage-soft' : 'hover:bg-oat/30'} ${selected ? 'ring-2 ring-olive' : ''} ${s.low_confidence ? 'border-b-2 border-dashed border-amber-ink' : ''}`}>
        {draft !== undefined ? <span className="italic">{draft}</span>
          : !s.text ? <span className="italic text-muted">{t('notSpeechShown')}</span>
            : s.tokens.map(([word, kind], i) => <span key={i}>{i > 0 && ' '}<span className={kind ? `rounded px-0.5 ${MARK[kind] ?? ''}` : ''}>{word}</span></span>)}
        {attention && <CircleAlert aria-label={t('needsAttention')} className="ms-1 inline size-4 align-[-2px] text-terracotta" />}
        {s.corrected && <span className="sr-only"> ({t('corrected')})</span>}
      </span>{' '}
    </>
  )
}

function RoleChoice({ label, value, decided, onChoose, disabled, testid }: { label: string; value: Role | null; decided: boolean; onChoose: (r: Role) => void; disabled: boolean; testid: string }) {
  const { t } = useText()
  return (
    <div role="radiogroup" aria-label={label} data-testid={testid} className="flex flex-wrap gap-1 rounded-lg bg-ivory p-0.5 text-sm">
      {ROLES.map((r) => (
        <button key={r} type="button" role="radio" aria-checked={value === r} disabled={disabled} onClick={() => onChoose(r)}
          title={value === r && !decided ? t('proposedChoose') : undefined}
          className={`min-h-9 rounded-md px-2.5 font-semibold ${value === r ? (decided ? 'bg-olive text-white' : 'border-2 border-dashed border-olive bg-white text-olive-dark') : 'hover:bg-oat/40'}`}>
          {t(roleKey(r))}
        </button>
      ))}
    </div>
  )
}

function Details({ ctx, segment: s, readOnly, dirty, act, onReset, single }: {
  ctx: VisitApi; segment: Segment; readOnly: boolean; dirty: boolean; act: (action: string, body: object) => Promise<unknown>; onReset: () => void; single: boolean
}) {
  const { t } = useText()
  const pending = s.warnings.filter((w) => w.status === 'open')
  const decided = s.warnings.filter((w) => w.status !== 'open')
  return (
    <div id="segment-details" data-open-warnings={pending.length} className="space-y-2 rounded-xl border border-oat bg-white p-3">
      <p className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-bold">{t('selectedSentence')}</span>
        <bdi dir="ltr" className="tabular-nums">{clock(s.start)}–{clock(s.end)}</bdi>
        {s.corrected && <Badge>{t('corrected')}</Badge>}
      </p>
      {(s.corrected || dirty) && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-muted">{t('originalText')}: <span dir="auto">{s.original_text}</span></span>
          {!readOnly && <Button data-testid="reset-text" className="!min-h-9 !px-3 text-sm" disabled={ctx.busy} onClick={onReset}><RotateCcw aria-hidden className="size-4" />{t('resetText')}</Button>}
        </div>
      )}
      {s.speaker && (
        <div className="space-y-1">
          {s.speaker.overlap_hint && <Alert tone="warning">{t('overlapHint')}</Alert>}
          {!readOnly && single && s.text.trim() && (
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span className="font-semibold">{t('speakerOfSentence')}</span>
              <RoleChoice label={t('speakerOfSentence')} value={shownRole(s)} decided={VERIFIED.includes(s.speaker.status)} testid="segment-speaker" disabled={ctx.busy}
                onChoose={(role) => void act('segment_speaker', { segment_id: s.id, role })} />
            </div>
          )}
          <p className="text-sm text-muted">{s.speaker.status_text}</p>
        </div>
      )}
      {pending.length === 0 ? <p className="text-sm text-olive-dark">{t('noWarnings')}</p> : pending.map((w) => (
        <WarningCard key={w.id} warning={w} readOnly={readOnly} busy={ctx.busy} dirty={dirty} corrected={s.corrected}
          onAction={(action, extra) => void act(action, { segment_id: s.id, warning_id: w.id, ...extra })} onNotSpeech={() => void act('not_speech', { segment_id: s.id })} />
      ))}
      {decided.length > 0 && <p className="text-sm text-muted">{t('decided')}: {decided.map((w) => w.title).join(' · ')}</p>}
    </div>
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
            <><Button data-testid="not-speech" variant="primary" disabled={busy} onClick={onNotSpeech}>{t('notSpeech')}</Button><Button data-testid="keep" disabled={busy} onClick={() => onAction('keep')}>{t('keepAsHeard')}</Button></>
          ) : w.suggestion ? (
            // an unsaved edit is saved before the suggestion is applied (act flushes it first)
            <><Button data-testid="apply" variant="primary" disabled={busy} onClick={() => onAction('apply', { index: 0 })}>{t('apply')}</Button><Button data-testid="keep" disabled={busy} onClick={() => onAction('keep')}>{t('keepAsHeard')}</Button></>
          ) : (
            <><Button data-testid="confirm-item" variant="primary" disabled={busy} onClick={() => onAction('keep')}>{t('confirmItem')}</Button>{(corrected || dirty) && <Button disabled={busy} onClick={() => onAction('fixed')}>{t('markFixed')}</Button>}</>
          )}
          {!w.blocking && !dismissing && <Button data-testid="dismiss" disabled={busy} onClick={() => setDismissing(true)}>{t('dismiss')}</Button>}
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
  if (!voices.length) return null
  return (
    <Card aria-labelledby="voices-title" className="space-y-2">
      <h2 id="voices-title" className="text-lg font-bold">{t('voicesTitle')}</h2>
      <p className="text-sm text-muted">{t('voicesNote')}</p>
      {close && <Alert tone="warning">{t('closeVoices')}</Alert>}
      <div className="grid gap-2 md:grid-cols-2">
        {voices.map((v) => {
          const role = v.role_status !== 'proposed' ? v.role : v.proposed_role
          return (
            <div key={v.id} className="space-y-2 rounded-xl border border-oat p-2" data-voice={v.id}>
              <p className="flex flex-wrap items-center gap-2 text-sm font-semibold">
                {t('voice')} <bdi dir="ltr">{v.id}</bdi> · <bdi dir="ltr" className="tabular-nums">{clock(v.seconds)}</bdi>
                {v.pending > 0 && <Badge tone="warning">{v.pending} · {t('voicePending')}</Badge>}
              </p>
              {v.sample_segment && <audio controls preload="none" src={`/api/visits/${ctx.visit.id}/segments/${v.sample_segment}/audio`} className="h-10 w-full" aria-label={`${t('voice')} ${v.id}`} />}
              {!readOnly && (
                // one click: the chosen role is applied at once to this voice's clearly attributed segments
                <RoleChoice label={`${t('voice')} ${v.id}`} value={role} decided={v.role_status !== 'proposed' && v.pending === 0} testid="voice-role" disabled={ctx.busy}
                  onChoose={(r) => void ctx.run('POST', '/review/voice_role', { cluster_id: v.id, role: r })} />
              )}
            </div>
          )
        })}
      </div>
    </Card>
  )
}

function Approval({ ctx, flush, version, onShowOpen }: { ctx: VisitApi; flush: () => Promise<void>; version: () => string; onShowOpen: () => void }) {
  const { t } = useText()
  const blockers = ctx.visit.blockers ?? []
  return (
    <Card className="space-y-3">
      <h2 className="text-lg font-bold">{t('finalApproval')}</h2>
      {blockers.length ? (
        <Alert tone="warning" title={t('approvalBlocked')}>
          <ul className="list-disc ps-5">{blockers.map((b) => <li key={b.code}>{b.text}</li>)}</ul>
          <button type="button" data-testid="show-open" onClick={onShowOpen} className="mt-1 min-h-9 font-semibold underline underline-offset-4">{t('showOpen')}</button>
        </Alert>
      ) : <Alert tone="success">{t('readyToApprove')}</Alert>}
      {/* the attestation is stated next to the one button that gives it; nothing is approved without this click */}
      <p id="attestation" data-testid="attestation" className="font-semibold">{t('attest')}</p>
      <Button data-testid="approve-transcript" variant="approve" aria-describedby="attestation" disabled={ctx.busy || blockers.length > 0}
        onClick={async () => { await flush(); void ctx.run('POST', '/approve-transcript', { attested: true, version: version() }) }}>
        {blockers.length ? <Lock aria-hidden className="size-5" /> : <Check aria-hidden className="size-5" />}{t('approveTranscript')}
      </Button>
    </Card>
  )
}
