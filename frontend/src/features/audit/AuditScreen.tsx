import { Check, Clock, RefreshCw, ShieldAlert, ShieldCheck, TriangleAlert, X } from 'lucide-react'
import { useEffect } from 'react'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { PageHeader } from '../../components/ui/PageHeader'
import { segmentLabel } from '../../domain/transcript'
import { useI18n } from '../../i18n/I18nProvider'
import type { Key } from '../../i18n/translations'
import { NoVisit } from '../visit/NoVisit'
import { useVisit, type Mode } from '../visit/visit'

/** Event codes of the demo store and of the Python audit log. An unknown code is shown as it is. */
const labels = (mode: Mode): Record<string, Key> => ({
  consent_recorded: 'evConsent',
  segment_corrected: 'evSegmentCorrected',
  segment_confirmed: 'evSegmentConfirmed',
  speaker_changed: 'evSpeaker',
  statement_edited: 'evStatement',
  suggestion_accepted: 'statusAccepted',
  suggestion_rejected: 'statusRejected',
  note_approved: mode === 'api' ? 'evNoteApproved' : 'evApproved',
  note_invalidated: mode === 'api' ? 'evDraftDiscarded' : 'evInvalidated',
  referral_previewed: 'evReferral',
  transcript_created: 'evTranscript',
  note_drafted: 'evDrafted',
  note_rejected: 'evNoteRejected',
  referral_created: 'evReferralCreated',
  completed_without_referral: 'evCompleted',
  step_rejected: 'evStepRejected',
  guardrail_blocked: 'evGuardrail',
  module_failed: 'evModuleFailed',
  module_refused: 'evRefused',
})

const REFUSALS = new Set(['step_rejected', 'guardrail_blocked', 'module_failed', 'module_refused'])

function Status({ type }: { type: string }) {
  const { t } = useI18n()
  if (type === 'suggestion_rejected' || type === 'note_rejected') return <Badge tone="rejected" icon={X}>{t('auditRejected')}</Badge>
  if (type === 'note_invalidated') return <Badge tone="warning" icon={TriangleAlert}>{t('auditWithdrawn')}</Badge>
  if (REFUSALS.has(type)) return <Badge tone="warning" icon={TriangleAlert}>{t('auditRejected')}</Badge>
  return <Badge tone="ok" icon={Check}>{t('auditRecorded')}</Badge>
}

export function AuditScreen() {
  const visit = useVisit()
  return visit.mode === 'api' && !visit.started ? <NoVisit /> : <Audit />
}

function Audit() {
  const { t, locale } = useI18n()
  const visit = useVisit()
  const { auditRows: events, mode, encounterId, loadAudit } = visit
  const time = new Intl.DateTimeFormat(locale, { timeStyle: 'medium' })
  const names = labels(mode)

  useEffect(() => {
    void loadAudit()
    // Reload when the page opens or the visit changes; loadAudit reads the current visit itself.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [encounterId])

  return (
    <>
      <PageHeader title={t('auditTitle')} note={t(mode === 'api' ? 'apiAuditNotice' : 'auditNotice')}>
        {mode === 'api' && (
          <div className="flex flex-wrap items-center gap-2">
            {visit.chainOk !== null && (
              <Badge tone={visit.chainOk ? 'ok' : 'warning'} icon={visit.chainOk ? ShieldCheck : ShieldAlert}>
                {t(visit.chainOk ? 'auditChainOk' : 'auditChainBroken')}
              </Badge>
            )}
            <Button disabled={visit.busy} onClick={() => void loadAudit()}>
              <RefreshCw aria-hidden className="size-5" />
              {t('refresh')}
            </Button>
          </div>
        )}
      </PageHeader>
      <Card>
        {events.length === 0 ? (
          <p className="flex items-center justify-center gap-2 py-8 text-muted">
            <Clock aria-hidden className="size-5" />
            {t('auditEmpty')}
          </p>
        ) : (
          <div className="overflow-x-auto" tabIndex={0}>
            <table className="w-full min-w-xl text-start">
              <caption className="sr-only">{t('auditTitle')}</caption>
              <thead>
                <tr className="border-b border-oat">
                  {(['auditTime', 'auditEvent', 'auditActor', 'auditStatus', 'auditSources'] as const).map((key) => (
                    <th key={key} scope="col" className="p-2 text-start">{t(key)}</th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-oat">
                {events.map((e) => (
                  <tr key={e.id}>
                    <td className="p-2 tabular-nums">
                      <time dateTime={e.at.toISOString()}>{time.format(e.at)}</time>
                    </td>
                    <td className="p-2 font-semibold">{names[e.type] ? t(names[e.type]) : <bdi dir="ltr">{e.type}</bdi>}</td>
                    <td className="p-2"><bdi dir="ltr">{e.actor}</bdi></td>
                    <td className="p-2"><Status type={e.type} /></td>
                    <td className="p-2"><bdi dir="ltr">{e.sourceIds.map(segmentLabel).join(', ') || '—'}</bdi></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </>
  )
}
