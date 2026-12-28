import { AppShell } from './components/shell/AppShell'
import { DemoStoreProvider } from './features/demo/DemoStore'
import { ReviewScreen } from './features/review/ReviewScreen'
import { TranscriptScreen } from './features/transcript/TranscriptScreen'
import { I18nProvider } from './i18n/I18nProvider'
import { NavigationProvider, useNavigation } from './navigation/Navigation'

function CurrentScreen() {
  return useNavigation().page === 'transcript' ? <TranscriptScreen /> : <ReviewScreen />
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
