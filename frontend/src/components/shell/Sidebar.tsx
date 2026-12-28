import { CirclePlus, Clock, FileText, Forward, Lock, PencilLine } from 'lucide-react'
import { useI18n } from '../../i18n/I18nProvider'
import { useNavigation } from '../../navigation/Navigation'
import { Logo } from './Logo'

const items = [
  { key: 'navNewVisit', icon: CirclePlus, page: null },
  { key: 'navTranscript', icon: FileText, page: 'transcript' },
  { key: 'navDraft', icon: PencilLine, page: 'draft' },
  { key: 'navReferral', icon: Forward, page: null },
  { key: 'navAudit', icon: Clock, page: null },
] as const

export function Sidebar() {
  const { t } = useI18n()
  const { page: current, navigate } = useNavigation()
  return (
    <div className="on-dark bg-olive-dark text-ivory md:w-52 md:shrink-0 xl:w-64">
      <div className="flex justify-center border-b border-white/20 p-2 md:p-4 md:py-6">
        <Logo />
      </div>
      <nav aria-label={t('mainNav')}>
        {/* one scrolling row on small screens; focusable so the keyboard can scroll it */}
        <ul tabIndex={0} className="flex gap-2 overflow-x-auto p-2 md:flex-col md:overflow-visible md:p-3">
          {items.map(({ key, icon: Icon, page }) => {
            const active = page === current
            return (
            <li key={key} className="shrink-0">
              <button
                type="button"
                disabled={!page}
                onClick={() => page && navigate(page)}
                aria-current={active ? 'page' : undefined}
                className={`flex min-h-11 w-full items-center gap-2 whitespace-nowrap rounded-lg px-3 py-2 md:gap-3 md:whitespace-normal text-start font-semibold ${active ? 'bg-ivory text-espresso' : page ? 'text-ivory hover:bg-white/10' : 'text-ivory/70'}`}
              >
                <Icon aria-hidden className="size-5 shrink-0" />
                <span>
                  {t(key)}
                  {!page && <span className="sr-only text-xs font-normal md:not-sr-only md:block">{t('unavailable')}</span>}
                </span>
                {!page && <Lock aria-hidden className="size-3.5 shrink-0 md:hidden" />}
              </button>
            </li>
            )
          })}
        </ul>
      </nav>
    </div>
  )
}
