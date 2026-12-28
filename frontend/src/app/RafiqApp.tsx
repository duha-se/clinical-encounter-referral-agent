import { useEffect } from 'react'
import { I18nProvider, useI18n } from '../i18n/I18nProvider'
import type { Lang } from '../i18n/translations'
import { setApiLang } from './api/client'
import { AuthProvider, useAuth } from './auth'
import { useRoute } from './router'
import { AuditScreen } from './screens/AuditScreen'
import { AuthScreen } from './screens/AuthScreen'
import { PatientScreen } from './screens/PatientScreen'
import { PatientsScreen } from './screens/PatientsScreen'
import { VisitsScreen } from './screens/VisitsScreen'
import { Frame } from './shell'
import { useText } from './text'
import { Spinner } from './ui'
import { VisitScreen } from './visit/VisitScreen'

const STORED = 'rafiq.lang'
const storage = {  // storage can be unavailable (blocked by the browser): the language then simply is not remembered
  get: () => { try { return window.localStorage?.getItem(STORED) ?? null } catch { return null } },
  set: (v: string) => { try { window.localStorage?.setItem(STORED, v) } catch { /* not remembered */ } },
}

function Language() {
  const { lang, setLang } = useI18n()
  useEffect(() => {
    const saved = storage.get() as Lang | null
    if (saved && saved !== lang && ['ar', 'he', 'en'].includes(saved)) setLang(saved)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  useEffect(() => { setApiLang(lang); storage.set(lang) }, [lang])
  return null
}

function Screens() {
  const { doctor, checking } = useAuth()
  const { t } = useText()
  const route = useRoute()
  if (checking) return <Spinner label={t('loading')} />
  if (!doctor) return <AuthScreen />
  return (
    <Frame route={route}>
      {route.name === 'patients' && <PatientsScreen />}
      {route.name === 'patient' && <PatientScreen key={route.id} id={route.id} />}
      {route.name === 'visits' && <VisitsScreen />}
      {route.name === 'visit' && <VisitScreen key={route.id} id={route.id} />}
      {route.name === 'audit' && <AuditScreen visit={route.visit} />}
    </Frame>
  )
}

export function RafiqApp() {
  return (
    <I18nProvider>
      <Language />
      <AuthProvider>
        <Screens />
      </AuthProvider>
    </I18nProvider>
  )
}
