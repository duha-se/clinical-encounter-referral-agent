import { FileAudio, Mic, Play, Square, Trash2, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { api } from '../api/client'
import type { Sample } from '../api/types'
import { useText } from '../text'
import { Alert, clock, Field, inputClass } from '../ui'
import type { VisitApi } from './VisitScreen'

const LANGS = ['ar', 'he', 'en']
const MAX_SECONDS = 600  // the project limit; the backend refuses longer recordings anyway
type Source = 'microphone' | 'upload' | 'demo'

export function IntakePanel({ ctx }: { ctx: VisitApi }) {
  const { t, lang } = useText()
  const { visit, busy, run } = ctx
  const [source, setSource] = useState<Source>((visit.consent.valid && visit.source) || 'microphone')
  const [samples, setSamples] = useState<Sample[] | null>(null)
  const [sample, setSample] = useState<string>('')
  const [language, setLanguage] = useState(LANGS.includes(visit.settings.language) ? visit.settings.language : lang)
  const [length, setLength] = useState<number | null>(null)  // seconds of the staged recording
  const recorded = useRef<number | null>(null)
  const consented = visit.consent.valid && visit.consent.source === source

  useEffect(() => {
    api<{ samples: Sample[] }>('GET', '/samples').then((r) => {
      setSamples(r.samples)
      setSample((s) => s || r.samples.find((x) => x.language === lang)?.id || r.samples[0]?.id || '')
    }).catch(() => setSamples([]))
  }, [lang])
  useEffect(() => { if (!visit.staged) setLength(null) }, [visit.staged])

  const chooseSource = async (next: Source) => {
    if (next === source) return
    if (visit.consent.valid) await run('DELETE', '/consent')  // one consent covers one source and one recording
    setSource(next)
  }
  const toggleConsent = (checked: boolean) => run(checked ? 'POST' : 'DELETE', '/consent', checked ? { source } : undefined)
  const chosen = samples?.find((s) => s.id === sample)
  const ready = consented && (source === 'demo' ? !!chosen : visit.staged)
  const start = () => run('POST', '/start', { sample_id: source === 'demo' ? sample : null, language })

  return (
    <div className="grid gap-4 lg:grid-cols-[3fr_2fr]">
      <Card className="space-y-4">
        <h2 className="text-xl font-bold">{t('intakeTitle')}</h2>
        {visit.phase === 'failed' && <FailedNote ctx={ctx} />}
        <div role="radiogroup" aria-label={t('sourceLabel')} className="flex flex-wrap gap-1 rounded-xl bg-ivory p-1">
          {(['microphone', 'upload', 'demo'] as const).map((s) => (
            <button key={s} type="button" role="radio" data-testid={`source-${s}`} aria-checked={source === s} disabled={busy} onClick={() => void chooseSource(s)}
              className={`min-h-11 flex-1 rounded-lg px-3 font-semibold ${source === s ? 'bg-olive text-white' : 'hover:bg-oat/40'}`}>
              {t(s === 'microphone' ? 'sourceMicrophone' : s === 'upload' ? 'sourceUpload' : 'sourceDemo')}
            </button>
          ))}
        </div>

        {source === 'demo' && (
          samples === null ? null : samples.length === 0 ? <Alert>{t('noSamples')}</Alert> : (
            <div className="space-y-2">
              <Field label={t('sampleLabel')}>
                <select data-testid="sample-select" value={sample} disabled={busy} onChange={async (e) => {
                  if (visit.consent.valid) await run('DELETE', '/consent')  // another recording needs a new consent
                  setSample(e.target.value)
                }} className={inputClass}>
                  {samples.map((s) => (
                    <option key={s.id} value={s.id}>
                      {[t(s.language === 'ar' ? 'langAr' : s.language === 'he' ? 'langHe' : 'langEn'), s.title, clock(s.duration),
                        t(s.origin === 'synthetic_voice' ? 'sampleSynthetic' : 'sampleSimulated')].join(' · ')}
                    </option>
                  ))}
                </select>
              </Field>
              {chosen && (
                <>
                  <audio key={chosen.id} controls preload="metadata" src={`/api/samples/audio?id=${encodeURIComponent(chosen.id)}`} className="w-full" aria-label={chosen.title} />
                  <p className="text-sm text-muted">
                    {t(chosen.origin === 'synthetic_voice' ? 'sampleSyntheticNote' : 'sampleSimulatedNote')}
                    {chosen.credit && ` ${t('sampleCredit')}: ${chosen.credit} (CC BY 4.0).`}
                  </p>
                </>
              )}
            </div>
          )
        )}

        <div className="space-y-2 rounded-xl border border-oat p-3">
          <p className="font-bold">{t('consentTitle')}</p>
          <p className="text-sm">{t('consentText')}</p>
          <label className="flex min-h-11 items-start gap-3">
            <input data-testid="consent" type="checkbox" checked={consented} disabled={busy} onChange={(e) => void toggleConsent(e.target.checked)} className="mt-1 size-5 shrink-0 accent-olive" />
            <span className="font-semibold">{t('consentConfirm')}</span>
          </label>
          <p className="text-xs text-muted">{t('consentLimits')}</p>
        </div>

        {source !== 'demo' && (!consented ? <p className="text-sm text-muted">{t('consentFirst')}</p>
          : visit.staged ? (
            <div className="space-y-2">
              <p className="font-semibold">{t('recordingReady')}</p>
              <audio controls preload="metadata" src={`/api/visits/${visit.id}/audio?which=staged&v=${visit.consent.source}`} className="w-full" aria-label={t('fullRecording')}
                onLoadedMetadata={(e) => setLength(Number.isFinite(e.currentTarget.duration) ? e.currentTarget.duration : recorded.current)} />
              {length !== null && <p className="text-sm text-muted" data-testid="staged-duration">{t('duration')}: <bdi dir="ltr" className="tabular-nums">{clock(length)}</bdi> / {clock(MAX_SECONDS)}</p>}
              <Button disabled={busy} onClick={() => void run('DELETE', '/consent')}><Trash2 aria-hidden className="size-5" />{t('discardRecording')}</Button>
            </div>
          ) : source === 'microphone' ? <Recorder ctx={ctx} onDone={(sec) => { recorded.current = sec }} /> : <Uploader ctx={ctx} />)}
      </Card>

      <Card className="space-y-4 self-start">
        <Field label={t('speechLanguage')}>
          <select data-testid="language" value={language} onChange={(e) => setLanguage(e.target.value)} className={inputClass}>
            <option value="ar">{t('langAr')}</option>
            <option value="he">{t('langHe')}</option>
            <option value="en">{t('langEn')}</option>
          </select>
        </Field>
        {source === 'demo' && chosen && language !== chosen.language && <Alert tone="warning">{t('languageDiffers')}</Alert>}
        <p className="text-sm text-muted">{t('maxDuration')}</p>
        <Button data-testid="start" variant="approve" className="w-full" disabled={!ready || busy} onClick={() => void start()}>
          <Play aria-hidden className="size-5 rtl:-scale-x-100" />{t('startTranscription')}
        </Button>
        {visit.consent.valid && <Withdraw ctx={ctx} />}
      </Card>
    </div>
  )
}

function FailedNote({ ctx }: { ctx: VisitApi }) {
  const { t } = useText()
  const code = ctx.visit.error?.[1]
  const text = code === 'interrupted' ? t('interrupted') : code === 'cancelled_by_clinician' ? t('cancelledText') : ctx.visit.error_text
  return <Alert tone="warning" title={t(code === 'cancelled_by_clinician' ? 'cancelledTitle' : 'failedTitle')}>{text}<br />{t('tryAgain')}</Alert>
}

function Uploader({ ctx }: { ctx: VisitApi }) {
  const { t } = useText()
  return (
    <Field label={t('uploadLabel')}>
      <span className="flex items-center gap-2">
        <FileAudio aria-hidden className="size-5" />
        <input data-testid="upload" type="file" accept="audio/*,.wav,.mp3,.m4a,.ogg,.webm,.flac" disabled={ctx.busy}
          onChange={(e) => { const f = e.target.files?.[0]; if (f) void ctx.run('PUT', '/audio', undefined, { data: f, name: f.name }) }}
          className="block w-full font-normal" />
      </span>
    </Field>
  )
}

function Recorder({ ctx, onDone }: { ctx: VisitApi; onDone: (seconds: number) => void }) {
  const { t } = useText()
  const [recording, setRecording] = useState(false)
  const [seconds, setSeconds] = useState(0)
  const [denied, setDenied] = useState(false)
  const rec = useRef<MediaRecorder | null>(null)
  const tick = useRef<number | undefined>(undefined)

  useEffect(() => () => { window.clearInterval(tick.current); rec.current?.stream.getTracks().forEach((x) => x.stop()) }, [])

  const stop = () => rec.current?.state === 'recording' && rec.current.stop()
  const startRec = async () => {
    setDenied(false)
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      const chunks: Blob[] = []
      const r = new MediaRecorder(stream)
      r.ondataavailable = (e) => e.data.size && chunks.push(e.data)
      r.onstop = () => {
        window.clearInterval(tick.current)
        stream.getTracks().forEach((x) => x.stop())
        setRecording(false)
        onDone((Date.now() - began) / 1000)
        void ctx.run('PUT', '/audio', undefined, { data: new Blob(chunks, { type: r.mimeType }), name: 'recording' })
      }
      rec.current = r
      const began = Date.now()
      r.start(1000)
      setSeconds(0)
      setRecording(true)
      tick.current = window.setInterval(() => {
        const s = (Date.now() - began) / 1000
        setSeconds(s)
        if (s >= MAX_SECONDS) stop()
      }, 250)
    } catch {
      setDenied(true)
    }
  }

  return (
    <div className="space-y-2">
      {recording ? (
        <div className="flex flex-wrap items-center gap-3">
          <span role="status" className="flex items-center gap-2 font-semibold text-terracotta"><span aria-hidden className="size-3 animate-pulse rounded-full bg-terracotta" />{t('recordingNow')} <bdi dir="ltr" className="tabular-nums">{clock(seconds)} / {clock(MAX_SECONDS)}</bdi></span>
          <Button data-testid="record-stop" variant="primary" onClick={stop}><Square aria-hidden className="size-5" />{t('recordStop')}</Button>
        </div>
      ) : (
        <Button data-testid="record-start" variant="primary" disabled={ctx.busy} onClick={() => void startRec()}><Mic aria-hidden className="size-5" />{t('recordStart')}</Button>
      )}
      {denied && <Alert tone="warning">{t('micDenied')}</Alert>}
    </div>
  )
}

export function Withdraw({ ctx }: { ctx: VisitApi }) {
  const { t } = useText()
  const [asking, setAsking] = useState(false)
  if (!asking) return <Button data-testid="withdraw" className="w-full" onClick={() => setAsking(true)}><X aria-hidden className="size-5" />{t('withdrawConsent')}</Button>
  return (
    <div role="alertdialog" aria-label={t('withdrawConsent')} className="space-y-2 rounded-xl border border-amber-line bg-amber-soft p-3">
      <p className="text-sm text-amber-ink">{t('withdrawNote')}</p>
      <div className="flex flex-wrap gap-2">
        <Button data-testid="withdraw-confirm" variant="primary" disabled={ctx.busy} onClick={() => void ctx.run('POST', '/withdraw')}>{t('withdrawConfirm')}</Button>
        <Button onClick={() => setAsking(false)}>{t('cancel')}</Button>
      </div>
    </div>
  )
}

export function ProcessingPanel({ ctx }: { ctx: VisitApi }) {
  const { t, locale } = useText()
  const p = ctx.visit.progress
  return (
    <Card className="space-y-4">
      <h2 className="text-xl font-bold">{t('processingTitle')}</h2>
      {p && (
        <>
          <div className="h-3 overflow-hidden rounded-full bg-oat" role="progressbar" aria-valuemin={0} aria-valuemax={p.total} aria-valuenow={p.done} aria-label={p.label}>
            <div className="h-full bg-olive transition-all rtl:ms-auto" style={{ width: `${Math.max(4, (100 * p.done) / p.total)}%` }} />
          </div>
          <p className="flex flex-wrap gap-x-4 font-semibold">
            <span>{p.label}</span>
            <span className="text-muted">{t('stepOf')} {Math.min(p.done + 1, p.total)} {t('of')} {p.total}</span>
            <span className="text-muted">{t('elapsed')}: <bdi dir="ltr" className="tabular-nums">{new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }).format(p.elapsed)} s</bdi></span>
          </p>
        </>
      )}
      <p className="text-sm text-muted">{t('processingNote')}</p>
      <div className="flex flex-wrap gap-3">
        <Button data-testid="cancel" disabled={ctx.busy} onClick={() => void ctx.run('POST', '/cancel')}><X aria-hidden className="size-5" />{t('cancelProcessing')}</Button>
        <div className="min-w-64"><Withdraw ctx={ctx} /></div>
      </div>
    </Card>
  )
}

export function StoppedPanel({ ctx }: { ctx: VisitApi }) {
  const { t } = useText()
  return <Card><Alert tone="warning" title={t('withdrawnTitle')}>{t('withdrawnText')}</Alert>{ctx.visit.error_text && <p className="mt-2 text-sm">{ctx.visit.error_text}</p>}</Card>
}
