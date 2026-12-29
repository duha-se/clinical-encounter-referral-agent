import { CalendarDays, House } from 'lucide-react'
import { demoVisit } from '../../fixtures/demoVisit'
import { useVisit } from '../../features/visit/visit'
import { useI18n } from '../../i18n/I18nProvider'
import { languages } from '../../i18n/translations'
import { useNavigation } from '../../navigation/Navigation'
import { Badge } from '../ui/Badge'

const crumbs = {
  transcript: 'navTranscript',
  draft: 'navDraft',
  referral: 'navReferral',
  audit: 'navAudit',
} as const

export function TopBar() {
  const { t, lang, locale, setLang } = useI18n()
  const { page } = useNavigation()
  const { doctorId } = useVisit()
  const date = new Intl.DateTimeFormat(locale, { dateStyle: 'long', timeZone: 'UTC' }).format(demoVisit.date)

  return (
    <header className="border-b border-oat">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-oat px-4 py-3 sm:px-6">
        <p className="flex items-center gap-2 font-semibold">
          <CalendarDays aria-hidden className="size-5" />
          {t('demoVisit')} · {date}
        </p>
        <Badge>
          {t('doctorId')}: <bdi dir="ltr">{doctorId}</bdi>
        </Badge>
        <div role="group" aria-label={t('language')} className="flex gap-1">
          {languages.map((l) => (
            <button
              key={l.code}
              type="button"
              lang={l.code}
              aria-pressed={lang === l.code}
              onClick={() => setLang(l.code)}
              className={`min-h-11 rounded-lg px-3 font-semibold ${lang === l.code ? 'bg-sage-soft text-olive-dark underline underline-offset-4' : 'hover:bg-oat/40'}`}
            >
              {l.label}
            </button>
          ))}
        </div>
      </div>
      <nav aria-label={t('breadcrumbs')} className="px-4 py-3 sm:px-6">
        <ol className="flex flex-wrap items-center gap-2">
          <li aria-current={page === 'new' ? 'page' : undefined} className="flex items-center gap-2">
            <House aria-hidden className="size-5" />
            {t('navNewVisit')}
          </li>
          {page !== 'new' && (
            <>
              <li aria-hidden>/</li>
              <li aria-current="page">{t(crumbs[page])}</li>
            </>
          )}
        </ol>
      </nav>
    </header>
  )
}
