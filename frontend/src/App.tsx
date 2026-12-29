import { useMemo, type ReactNode } from 'react'
import { clientFromEnv, type ApiClient } from './api/client'
import { AppShell } from './components/shell/AppShell'
import { AuditScreen } from './features/audit/AuditScreen'
import { DemoVisitProvider } from './features/demo/DemoVisitProvider'
import { ReferralScreen } from './features/referral/ReferralScreen'
import { ReviewScreen } from './features/review/ReviewScreen'
import { TranscriptScreen } from './features/transcript/TranscriptScreen'
import { ApiVisitProvider } from './features/visit/ApiVisitProvider'
import { NewVisitScreen } from './features/visit/NewVisitScreen'
import type { Mode } from './features/visit/visit'
import { I18nProvider } from './i18n/I18nProvider'
import { NavigationProvider, useNavigation, type Page } from './navigation/Navigation'

const screens: Record<Page, () => ReactNode> = {
  new: NewVisitScreen,
  transcript: TranscriptScreen,
  draft: ReviewScreen,
  referral: ReferralScreen,
  audit: AuditScreen,
}

function CurrentScreen() {
  const { page } = useNavigation()
  const Screen = screens[page]
  return <Screen />
}

/** ``VITE_USE_DEMO=1`` runs the offline preview (in-memory, no server). Otherwise every action goes to the API. */
export const defaultMode = (): Mode => (import.meta.env.VITE_USE_DEMO === '1' ? 'demo' : 'api')

export function App({ mode = defaultMode(), client }: { mode?: Mode; client?: ApiClient }) {
  const api = useMemo(() => client ?? (mode === 'api' ? clientFromEnv() : null), [client, mode])
  const shell = (
    <AppShell>
      <CurrentScreen />
    </AppShell>
  )
  return (
    <I18nProvider>
      <NavigationProvider>
        {mode === 'demo' || !api ? (
          <DemoVisitProvider>{shell}</DemoVisitProvider>
        ) : (
          <ApiVisitProvider client={api}>{shell}</ApiVisitProvider>
        )}
      </NavigationProvider>
    </I18nProvider>
  )
}
