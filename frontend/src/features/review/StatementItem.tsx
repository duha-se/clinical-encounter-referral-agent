import { Check, CircleAlert, PencilLine, X } from 'lucide-react'
import { Badge } from '../../components/ui/Badge'
import type { Statement } from '../../domain/types'
import { useI18n } from '../../i18n/I18nProvider'

function StatusBadge({ statement }: { statement: Statement }) {
  const { t } = useI18n()
  if (statement.kind === 'suggestion') {
    if (statement.review_status === 'accepted') return <Badge tone="ok" icon={Check}>{t('statusAccepted')}</Badge>
    if (statement.review_status === 'rejected') return <Badge tone="rejected" icon={X}>{t('statusRejected')}</Badge>
    return <Badge tone="warning" icon={CircleAlert}>{t('statusPending')}</Badge>
  }
  if (statement.edited) return <Badge icon={PencilLine}>{t('statusEdited')}</Badge>
  return <Badge tone="ok" icon={Check}>{t('statusSourced')}</Badge>
}

export function StatementItem({ statement, selected, onSelect }: { statement: Statement; selected: boolean; onSelect: () => void }) {
  const { t } = useI18n()
  return (
    <li>
      <button
        type="button"
        id={`statement-${statement.id}`}
        aria-pressed={selected}
        aria-controls="evidence-panel"
        onClick={onSelect}
        className={`flex min-h-11 w-full flex-wrap items-start justify-between gap-2 rounded-lg border-s-4 p-3 text-start ${selected ? 'border-olive bg-sage-soft/70' : 'border-transparent hover:bg-ivory'}`}
      >
        <span className="min-w-48 flex-1 text-lg">
          {statement.kind === 'suggestion' && <span className="font-bold">{t('suggestion')}: </span>}
          <span dir="auto" className={statement.review_status === 'rejected' ? 'line-through' : ''}>
            {statement.text}
          </span>
          {statement.references?.map((reference) => (
            <span key={reference} className="block text-sm text-muted">
              {t('reference')}: {reference}
            </span>
          ))}
        </span>
        <StatusBadge statement={statement} />
      </button>
    </li>
  )
}
