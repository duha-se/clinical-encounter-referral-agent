import { Clock, LogOut, Stethoscope, UserRound, Users } from 'lucide-react'
import type { ReactNode } from 'react'
import { Logo } from '../components/shell/Logo'
import { languages } from '../i18n/translations'
import { useAuth } from './auth'
import { go, type Route } from './router'
import { useText } from './text'

const items = [
  { key: 'navPatients', icon: Users, route: { name: 'patients' }, match: ['patients', 'patient'] },
  { key: 'navVisits', icon: Stethoscope, route: { name: 'visits' }, match: ['visits', 'visit'] },
  { key: 'navAudit', icon: Clock, route: { name: 'audit' }, match: ['audit'] },
  { key: 'navAccount', icon: UserRound, route: { name: 'account' }, match: ['account'] },
] as const

/** The sidebar is on the RIGHT in every language: in RTL a row starts on the right, in LTR the row is reversed. */
export function Frame({ route, children }: { route: Route; children: ReactNode }) {
  const { t, lang, setLang } = useText()
  const { doctor, signOut } = useAuth()
  return (
    <div className="flex min-h-screen flex-col md:flex-row ltr:md:flex-row-reverse">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:z-10 focus:bg-white focus:p-3">{t('skip')}</a>
      <aside className="on-dark bg-olive-dark text-ivory md:sticky md:top-0 md:h-screen md:w-56 md:shrink-0 xl:w-64" data-testid="sidebar">
        <div className="flex justify-center border-b border-white/20 p-2 md:p-4 md:py-6"><Logo /></div>
        <nav aria-label={t('mainNav')}>
          <ul className="flex gap-2 overflow-x-auto p-2 md:flex-col md:overflow-visible md:p-3">
            {items.map(({ key, icon: Icon, route: target, match }) => {
              const active = (match as readonly string[]).includes(route.name)
              return (
                <li key={key} className="shrink-0">
                  <button type="button" onClick={() => go(target as Route)} aria-current={active ? 'page' : undefined}
                    className={`flex min-h-11 w-full items-center gap-2 whitespace-nowrap rounded-lg px-3 py-2 text-start font-semibold md:gap-3 ${active ? 'bg-ivory text-espresso' : 'text-ivory hover:bg-white/10'}`}>
                    <Icon aria-hidden className="size-5 shrink-0" />
                    {t(key)}
                  </button>
                </li>
              )
            })}
          </ul>
        </nav>
      </aside>
      <div className="min-w-0 flex-1">
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-oat px-4 py-3 sm:px-6">
          {doctor && (
            <p className="flex flex-wrap items-center gap-2 text-sm">
              <span className="text-muted">{t('signedInAs')}:</span>
              <span className="font-semibold">{doctor.display_name}</span>
              <bdi dir="ltr" className="rounded-full bg-oat/50 px-2 py-0.5 text-xs" data-testid="doctor-email">{doctor.email ?? doctor.username}</bdi>
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <div role="group" aria-label={t('language')} className="flex gap-1">
              {languages.map((l) => (
                <button key={l.code} type="button" lang={l.code} aria-pressed={lang === l.code} onClick={() => setLang(l.code)}
                  className={`min-h-11 rounded-lg px-3 font-semibold ${lang === l.code ? 'bg-sage-soft text-olive-dark underline underline-offset-4' : 'hover:bg-oat/40'}`}>
                  {l.label}
                </button>
              ))}
            </div>
            {doctor && (
              <button type="button" onClick={() => void signOut()} className="inline-flex min-h-11 items-center gap-2 rounded-lg border border-sage bg-white px-3 font-semibold hover:bg-sage-soft">
                <LogOut aria-hidden className="size-5 rtl:-scale-x-100" />
                {t('signOut')}
              </button>
            )}
          </div>
        </header>
        <p className="border-b border-oat bg-amber-soft/60 px-4 py-1.5 text-sm text-amber-ink sm:px-6">{t('dataNotice')}</p>
        <main id="main" tabIndex={-1} className="mx-auto max-w-7xl space-y-4 p-4 outline-none sm:p-6">{children}</main>
      </div>
    </div>
  )
}

export function PageTitle({ title, note, children }: { title: string; note?: string; children?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 className="text-3xl font-bold">{title}</h1>
        {note && <p className="text-muted">{note}</p>}
      </div>
      {children}
    </div>
  )
}
