import { Check, Clock } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Card } from '../../components/ui/Card'
import { api, ApiError } from '../api/client'
import type { Visit, VisitAnswer } from '../api/types'
import { go } from '../router'
import { PhaseBadge } from '../screens/phase'
import { PageTitle } from '../shell'
import { useText, type TextKey } from '../text'
import { Alert, dateTime, Spinner } from '../ui'
import { DocumentationPanel } from './DocumentationPanel'
import { IntakePanel, ProcessingPanel, StoppedPanel } from './IntakePanel'
import { ReferralPanel } from './ReferralPanel'
import { ReviewPanel } from './ReviewPanel'

export type Step = 'recording' | 'transcript' | 'documentation' | 'referral'
const STEPS: { step: Step; label: TextKey }[] = [
  { step: 'recording', label: 'stepRecording' }, { step: 'transcript', label: 'stepTranscript' },
  { step: 'documentation', label: 'stepDocumentation' }, { step: 'referral', label: 'stepReferral' },
]

export function stepOf(phase: string): Step {
  if (phase === 'review') return 'transcript'
  if (['transcribed', 'note_drafted', 'note_rejected'].includes(phase)) return 'documentation'
  if (['note_approved', 'referral_ready', 'completed'].includes(phase)) return 'referral'
  return 'recording'
}

export type Message = { tone: 'success' | 'info' | 'warning' | 'error'; text: string; detail?: string[] } | null

/** Runs one API call and keeps the visit returned by the server (the only source of truth). */
export interface VisitApi {
  visit: Visit
  busy: boolean
  message: Message
  /** quiet: an autosave. No busy state and no success message; a refusal or an error is still shown. */
  run: (method: string, path: string, body?: unknown, raw?: { data: Blob; name?: string }, quiet?: boolean) => Promise<VisitAnswer | null>
  say: (m: Message) => void
}

export function VisitScreen({ id }: { id: string }) {
  const { t, locale, errorText } = useText()
  const [visit, setVisit] = useState<Visit | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, say] = useState<Message>(null)
  const [viewing, setViewing] = useState<Step | null>(null)
  const timer = useRef<number | undefined>(undefined)

  const load = useCallback(async () => {
    try {
      setVisit((await api<VisitAnswer>('GET', `/visits/${id}`)).visit)
    } catch (e) {
      setError(errorText(e instanceof ApiError ? e.code : 'generic'))
    }
  }, [id, errorText])

  useEffect(() => { void load() }, [load])
  useEffect(() => {  // poll only while the transcription runs
    window.clearTimeout(timer.current)
    if (visit?.phase === 'processing') timer.current = window.setTimeout(() => void load(), 1000)
    return () => window.clearTimeout(timer.current)
  }, [visit, load])

  const run: VisitApi['run'] = useCallback(async (method, path, body, raw, quiet = false) => {
    if (!quiet) {
      setBusy(true)
      say(null)
    }
    try {
      const r = await api<VisitAnswer>(method, `/visits/${id}${path}`, body, raw)
      setVisit(r.visit)
      if (r.feedback && r.feedback.level !== 'success') say({ tone: r.feedback.level, text: r.feedback.text })
      else if (r.feedback && !quiet) say({ tone: 'success', text: r.feedback.text })
      if (r.ok === false) say({ tone: 'error', text: t('err_generic'), detail: r.reasons })
      return r
    } catch (e) {
      say({ tone: 'error', text: errorText(e instanceof ApiError ? e.code : 'generic') })
      return null
    } finally {
      if (!quiet) setBusy(false)
    }
  }, [id, t, errorText])

  if (error) return <Alert tone="error">{error}</Alert>
  if (!visit) return <Spinner label={t('loading')} />

  const current = stepOf(visit.phase)
  const order = STEPS.findIndex((s) => s.step === current)
  const shown = viewing && STEPS.findIndex((s) => s.step === viewing) <= order ? viewing : current
  const ctx: VisitApi = { visit, busy, message, run, say }

  return (
    <>
      <PageTitle title={`${t('encounter')} ${visit.label}`} note={`${dateTime(locale, visit.created_at)} · ${t('noPatientIdentity')}`}>
        <div className="flex flex-wrap items-center gap-2">
          <PhaseBadge phase={visit.phase} />
          <button type="button" onClick={() => go({ name: 'audit', visit: visit.id })} className="inline-flex min-h-11 items-center gap-2 rounded-lg px-3 font-semibold underline underline-offset-4">
            <Clock aria-hidden className="size-5" />{t('navAudit')}
          </button>
        </div>
      </PageTitle>
      <Card aria-label={t('visitProgress')}>
        <ol className="flex flex-col gap-3 sm:flex-row sm:items-center">
          {STEPS.map(({ step, label }, i) => {
            const done = i < order, isCurrent = i === order, reachable = i <= order
            return (
              <li key={step} className="flex items-center gap-3 sm:flex-1 sm:last:flex-none">
                <button type="button" disabled={!reachable} onClick={() => setViewing(step)} aria-current={step === shown ? 'step' : undefined}
                  className={`flex min-h-11 items-center gap-3 rounded-lg px-2 text-start ${step === shown ? 'bg-sage-soft' : ''} disabled:cursor-default`}>
                  <span aria-hidden className={`grid size-10 shrink-0 place-items-center rounded-full border font-bold ${reachable ? 'border-olive bg-olive text-white' : 'border-muted text-muted'}`}>
                    {done ? <Check className="size-5" /> : i + 1}
                  </span>
                  <span>
                    <span className="block font-bold">{t(label)}</span>
                    <span className="block text-sm text-muted">{t(done ? 'done' : isCurrent ? 'current' : 'later')}</span>
                  </span>
                </button>
                {i < STEPS.length - 1 && <span aria-hidden className={`mx-2 hidden h-0.5 flex-1 sm:block ${done ? 'bg-olive' : 'bg-oat'}`} />}
              </li>
            )
          })}
        </ol>
      </Card>
      {message && <Alert tone={message.tone} title={message.text}>{message.detail?.length ? <ul className="list-disc ps-5">{message.detail.map((d) => <li key={d}>{d}</li>)}</ul> : null}</Alert>}
      {shown === 'recording' && (visit.phase === 'processing' ? <ProcessingPanel ctx={ctx} />
        : visit.phase === 'withdrawn' ? <StoppedPanel ctx={ctx} />
          : current === 'recording' ? <IntakePanel ctx={ctx} /> : <RecordingSummary visit={visit} locale={locale} />)}
      {shown === 'transcript' && <ReviewPanel ctx={ctx} readOnly={current !== 'transcript'} />}
      {shown === 'documentation' && <DocumentationPanel ctx={ctx} readOnly={current !== 'documentation'} />}
      {shown === 'referral' && <ReferralPanel ctx={ctx} />}
    </>
  )
}

function RecordingSummary({ visit, locale }: { visit: Visit; locale: string }) {
  const { t } = useText()
  const sec = (n?: number) => (n === undefined || n === null ? '—' : `${new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(n)} s`)
  return (
    <Card className="space-y-3">
      <h2 className="text-xl font-bold">{t('stepRecording')}</h2>
      <audio controls preload="none" src={`/api/visits/${visit.id}/audio`} className="w-full" aria-label={t('fullRecording')} />
      <dl className="grid gap-2 sm:grid-cols-3">
        <div><dt className="text-sm text-muted">{t('audioLength')}</dt><dd className="font-semibold tabular-nums">{sec(visit.timing.audio_seconds)}</dd></div>
        <div><dt className="text-sm text-muted">{t('processingTime')}</dt><dd className="font-semibold tabular-nums">{sec(visit.timing.processing_seconds)}</dd></div>
        <div><dt className="text-sm text-muted">{t('consentGiven')}</dt><dd className="font-semibold">{visit.consent.status ?? '—'}</dd></div>
      </dl>
    </Card>
  )
}
