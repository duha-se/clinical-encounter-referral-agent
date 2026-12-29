import { Check, Clock, TriangleAlert, X } from 'lucide-react'
import { Badge } from '../../components/ui/Badge'
import { Card } from '../../components/ui/Card'
import { PageHeader } from '../../components/ui/PageHeader'
import { segmentLabel } from '../../domain/transcript'
import { useI18n } from '../../i18n/I18nProvider'
import type { Key } from '../../i18n/translations'
import { useDemoStore, type EventType } from '../demo/DemoStore'

const labels: Record<EventType, Key> = {
  consent_recorded: 'evConsent',
  segment_corrected: 'evSegmentCorrected',
  segment_confirmed: 'evSegmentConfirmed',
  speaker_changed: 'evSpeaker',
  statement_edited: 'evStatement',
  suggestion_accepted: 'statusAccepted',
  suggestion_rejected: 'statusRejected',
  note_approved: 'evApproved',
  note_invalidated: 'evInvalidated',
  referral_previewed: 'evReferral',
}

function Status({ type }: { type: EventType }) {
  const { t } = useI18n()
  if (type === 'suggestion_rejected') return <Badge tone="rejected" icon={X}>{t('auditRejected')}</Badge>
  if (type === 'note_invalidated') return <Badge tone="warning" icon={TriangleAlert}>{t('auditWithdrawn')}</Badge>
  return <Badge tone="ok" icon={Check}>{t('auditRecorded')}</Badge>
}

export function AuditScreen() {
  const { t, locale } = useI18n()
  const { events } = useDemoStore()
  const time = new Intl.DateTimeFormat(locale, { timeStyle: 'medium' })

  return (
    <>
      <PageHeader title={t('auditTitle')} note={t('auditNotice')} />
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
                    <td className="p-2 font-semibold">{t(labels[e.type])}</td>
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
