import { ShieldAlert, ShieldCheck } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Badge } from '../../components/ui/Badge'
import { Card } from '../../components/ui/Card'
import { api, ApiError } from '../api/client'
import type { AuditEntry } from '../api/types'
import { go } from '../router'
import { PageTitle } from '../shell'
import { useText } from '../text'
import { Alert, dateTime, Spinner } from '../ui'

export function AuditScreen({ visit }: { visit?: string }) {
  const { t, locale, eventName, errorText } = useText()
  const [data, setData] = useState<{ events: AuditEntry[]; truncated?: boolean; chain: { ok: boolean; checked: number } } | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    setData(null)
    api<{ events: AuditEntry[]; truncated?: boolean; chain: { ok: boolean; checked: number } }>('GET', `/audit${visit ? `?visit_id=${visit}` : ''}`)
      .then(setData).catch((e) => setError(errorText(e instanceof ApiError ? e.code : 'generic')))
  }, [visit, errorText])

  return (
    <>
      <PageTitle title={t('auditTitle')} note={t('auditNote')}>
        {data && (data.chain.ok
          ? <Badge tone="ok" icon={ShieldCheck}>{t('chainOk')} · {data.chain.checked} {t('entries')}</Badge>
          : <Badge tone="rejected" icon={ShieldAlert}>{t('chainBroken')}</Badge>)}
      </PageTitle>
      {visit && (
        <div className="flex flex-wrap gap-2">
          <button type="button" className="min-h-11 rounded-lg px-3 font-semibold underline" onClick={() => go({ name: 'audit' })}>{t('allVisits')}</button>
          <button type="button" className="min-h-11 rounded-lg px-3 font-semibold underline" onClick={() => go({ name: 'visit', id: visit })}>{t('back')}</button>
        </div>
      )}
      {data?.truncated && <Alert>{t('auditTruncated')}</Alert>}
      <Card>
        {error ? <Alert tone="error">{error}</Alert> : data === null ? <Spinner label={t('loading')} /> : data.events.length === 0 ? (
          <p className="py-8 text-center text-muted">{t('auditEmpty')}</p>
        ) : (
          <div className="overflow-x-auto" tabIndex={0}>
            <table className="w-full min-w-2xl text-start">
              <caption className="sr-only">{t('auditTitle')}</caption>
              <thead>
                <tr className="border-b border-oat">
                  {(['time', 'event', 'encounter', 'actor', 'sources'] as const).map((k) => <th key={k} scope="col" className="p-2 text-start">{t(k)}</th>)}
                </tr>
              </thead>
              <tbody className="divide-y divide-oat">
                {data.events.map((e) => (
                  <tr key={e.id}>
                    <td className="p-2 text-sm tabular-nums"><time dateTime={e.ts}>{dateTime(locale, e.ts)}</time></td>
                    <td className="p-2 font-semibold">{eventName(e.event)}</td>
                    <td className="p-2"><button type="button" className="underline" onClick={() => go({ name: 'visit', id: e.visit_id })}><bdi dir="ltr" className="whitespace-nowrap font-mono text-sm">{e.encounter}</bdi></button></td>
                    <td className="p-2"><bdi dir="ltr">{e.actor === 'system' ? t('system') : e.actor}</bdi></td>
                    <td className="p-2"><bdi dir="ltr">{e.source_ids.join(', ') || '—'}</bdi></td>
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
