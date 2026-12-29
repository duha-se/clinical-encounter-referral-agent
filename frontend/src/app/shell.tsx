import { Clock, History, LogOut, Mic, PanelRightClose, PanelRightOpen, UserRound } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { Logo } from '../components/shell/Logo'
import { languages } from '../i18n/translations'
import { useAuth } from './auth'
import { go, type Route } from './router'
import { useText } from './text'

const items = [
  { key: 'navNew', icon: Mic, route: { name: 'new' }, match: ['new'] },
  { key: 'navVisits', icon: History, route: { name: 'visits' }, match: ['visits', 'visit'] },
  { key: 'navAudit', icon: Clock, route: { name: 'audit' }, match: ['audit'] },
  { key: 'navAccount', icon: UserRound, route: { name: 'account' }, match: ['account'] },
] as const

const SIDEBAR_KEY = 'rafiq.sidebar'  // the interface preference only: 'collapsed' or 'expanded'
const readCollapsed = () => { try { return localStorage.getItem(SIDEBAR_KEY) === 'collapsed' } catch { return false } }

/** The sidebar is on the RIGHT in every language: in RTL a row starts on the right, in LTR the row is reversed.
 * From the md breakpoint it can be collapsed to its icons (with tooltips); the choice is kept across reloads. */
export function Frame({ route, children }: { route: Route; children: ReactNode }) {
  const { t, lang, setLang } = useText()
  const { doctor, signOut } = useAuth()
  const [collapsed, setCollapsed] = useState(readCollapsed)
  const toggle = () => {
    const next = !collapsed
    setCollapsed(next)
    try { localStorage.setItem(SIDEBAR_KEY, next ? 'collapsed' : 'expanded') } catch { /* private mode: for this page only */ }
  }
  const ToggleIcon = collapsed ? PanelRightOpen : PanelRightClose
  return (
    <div className="flex min-h-screen flex-col md:flex-row ltr:md:flex-row-reverse">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:z-10 focus:bg-white focus:p-3">{t('skip')}</a>
      <aside data-testid="sidebar" data-collapsed={String(collapsed)}
        className={`on-dark z-20 bg-olive-dark text-ivory md:sticky md:top-0 md:h-screen md:shrink-0 md:overflow-visible md:transition-[width] md:duration-300 md:ease-in-out motion-reduce:transition-none ${collapsed ? 'md:w-[4.5rem]' : 'md:w-56 xl:w-64'}`}>
        {/* header: the logo and, from md up, the sidebar's own toggle (a control of the panel, not a menu item) */}
        <div className={`flex items-center justify-center gap-2 border-b border-white/20 p-2 md:py-5 ${collapsed ? 'md:flex-col md:px-1' : 'md:justify-between md:px-4'}`}>
          <Logo compact={collapsed} />
          <button type="button" data-testid="sidebar-toggle" onClick={toggle} aria-expanded={!collapsed} aria-controls="main-nav"
            aria-label={t(collapsed ? 'expandSidebar' : 'collapseSidebar')}
            className="group relative hidden size-9 shrink-0 place-items-center rounded-md text-ivory/75 transition-colors hover:bg-white/10 hover:text-ivory focus-visible:outline-2 focus-visible:outline-ivory md:grid">
            <ToggleIcon aria-hidden className="size-5" />
            <Tip>{t(collapsed ? 'expandSidebar' : 'collapseSidebar')}</Tip>
          </button>
        </div>
        <nav id="main-nav" aria-label={t('mainNav')}>
          <ul className="flex gap-2 overflow-x-auto p-2 md:flex-col md:overflow-visible md:p-3">
            {items.map(({ key, icon: Icon, route: target, match }) => {
              const active = (match as readonly string[]).includes(route.name)
              return (
                <li key={key} className="shrink-0">
                  <button type="button" onClick={() => go(target as Route)} aria-current={active ? 'page' : undefined}
                    className={`group relative flex min-h-11 w-full items-center gap-2 whitespace-nowrap rounded-lg px-3 py-2 text-start font-semibold md:gap-3 ${collapsed ? 'md:justify-center md:px-0' : ''} ${active ? 'bg-ivory text-espresso' : 'text-ivory hover:bg-white/10'}`}>
                    <Icon aria-hidden className="size-5 shrink-0" />
                    {/* collapsed: the same label becomes the tooltip (still the button's name for screen readers) */}
                    {collapsed ? <Tip>{t(key)}</Tip> : <span>{t(key)}</span>}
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
        <main id="main" tabIndex={-1} className={`mx-auto space-y-4 p-4 outline-none sm:p-6 ${collapsed ? 'max-w-[100rem]' : 'max-w-7xl'}`}>{children}</main>
      </div>
    </div>
  )
}

/** A tooltip to the left of its control (the sidebar is on the right in every language). It stays in the accessibility
 * tree (opacity only), so it is also the control's name when the control has no visible text. Only from md up. */
function Tip({ children }: { children: ReactNode }) {
  return (
    <span className="md:pointer-events-none md:absolute md:right-full md:top-1/2 md:z-30 md:mr-5 md:-translate-y-1/2 md:whitespace-nowrap md:rounded-md md:bg-espresso md:px-2 md:py-1 md:text-sm md:font-semibold md:text-white md:opacity-0 md:shadow md:transition-opacity md:delay-150 md:group-hover:opacity-100 md:group-focus-visible:opacity-100">
      {children}
    </span>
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
