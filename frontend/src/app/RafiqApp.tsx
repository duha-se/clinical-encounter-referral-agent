import { useEffect, useState } from 'react'
import { I18nProvider, useI18n } from '../i18n/I18nProvider'
import type { Lang } from '../i18n/translations'
import { setApiLang } from './api/client'
import { AuthProvider, useAuth } from './auth'
import { go, scrub, useRoute } from './router'
import { AuditScreen } from './screens/AuditScreen'
import { AccountScreen, PendingScreen } from './screens/AccountScreen'
import { AuthScreen, ResetScreen, VerifyScreen } from './screens/AuthScreen'
import { NewVisitScreen } from './screens/NewVisitScreen'
import { VisitsScreen } from './screens/VisitsScreen'
import { Frame } from './shell'
import { useText } from './text'
import { Alert, Spinner } from './ui'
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
  const [created] = useState(() => route.name === 'new' && route.google === 'created')
  if (checking) return <Spinner label={t('loading')} />
  // one-time email links work signed in or not (they need no session)
  if (route.name === 'verify') return <VerifyScreen token={route.token} />
  if (route.name === 'reset') return <ResetScreen token={route.token} />
  if (!doctor) return <AuthScreen route={route} />
  if (!doctor.clinician_approved) return <PendingScreen created={route.name === 'new' && route.google === 'created'} />
  if (route.name === 'signin' || route.name === 'register' || route.name === 'forgot') return <Redirect />
  return (
    <Frame route={route}>
      {route.name === 'account' && <AccountScreen google={route.google} />}
      {created && <CreatedNotice />}
      {route.name === 'new' && <NewVisitScreen />}
      {route.name === 'visits' && <VisitsScreen />}
      {route.name === 'visit' && <VisitScreen key={route.id} id={route.id} />}
      {route.name === 'audit' && <AuditScreen visit={route.visit} />}
    </Frame>
  )
}

/** After an account was created with Google and could open the app at once (local academic version). */
function CreatedNotice() {
  const { t } = useText()
  useEffect(() => { if (window.location.hash.includes('google=')) scrub({ name: 'new' }) }, [])
  return <Alert tone="success">{t('ok_created')}</Alert>
}

function Redirect() {
  useEffect(() => { go({ name: 'new' }) }, [])
  return null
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
