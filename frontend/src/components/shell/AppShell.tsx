import type { ReactNode } from 'react'
import { useI18n } from '../../i18n/I18nProvider'
import { ProblemNote } from '../ui/ProblemNote'
import { Sidebar } from './Sidebar'
import { TopBar } from './TopBar'

export function AppShell({ children }: { children: ReactNode }) {
  const { t } = useI18n()
  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:z-10 focus:bg-white focus:p-3">
        {t('skip')}
      </a>
      <Sidebar />
      <div className="min-w-0 flex-1">
        <TopBar />
        <main id="main" tabIndex={-1} className="mx-auto max-w-7xl space-y-4 p-4 sm:p-6">
          <ProblemNote />
          {children}
        </main>
      </div>
    </div>
  )
}
