import type { ReactNode } from 'react'
import { AppShell } from './components/shell/AppShell'
import { AuditScreen } from './features/audit/AuditScreen'
import { DemoStoreProvider } from './features/demo/DemoStore'
import { ReferralScreen } from './features/referral/ReferralScreen'
import { ReviewScreen } from './features/review/ReviewScreen'
import { TranscriptScreen } from './features/transcript/TranscriptScreen'
import { NewVisitScreen } from './features/visit/NewVisitScreen'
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

export function App() {
  return (
    <I18nProvider>
      <NavigationProvider>
        <DemoStoreProvider>
          <AppShell>
            <CurrentScreen />
          </AppShell>
        </DemoStoreProvider>
      </NavigationProvider>
    </I18nProvider>
  )
}
