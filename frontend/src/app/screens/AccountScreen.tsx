import { CircleCheck, CircleDashed, LogOut, RefreshCw } from 'lucide-react'
import { useEffect, useId, useState } from 'react'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { useAuth } from '../auth'
import { scrub } from '../router'
import { PageTitle } from '../shell'
import { useText } from '../text'
import { Alert } from '../ui'
import { AuthLayout, GoogleButton, PasswordInput } from './AuthScreen'

function Row({ label, ok, children }: { label: string; ok: boolean; children: React.ReactNode }) {
  const Icon = ok ? CircleCheck : CircleDashed
  return (
    <div className="flex items-start gap-3 border-b border-oat py-3 last:border-0">
      <Icon aria-hidden className={`mt-0.5 size-5 shrink-0 ${ok ? 'text-olive' : 'text-muted'}`} />
      <div className="min-w-0">
        <p className="text-sm text-muted">{label}</p>
        <div className="font-semibold">{children}</div>
      </div>
    </div>
  )
}

function Details() {
  const { t } = useText()
  const { doctor, config } = useAuth()
  const automatic = config?.clinical_approval_required === false
  if (!doctor) return null
  return (
    <div>
      <Row label={t('displayName')} ok>{doctor.display_name}</Row>
      <Row label={t('email')} ok={doctor.email_verified}>
        <bdi dir="ltr">{doctor.email}</bdi> · <span className="font-normal">{t(doctor.email_verified ? 'emailVerified' : 'emailUnverified')}</span>
      </Row>
      <Row label={t('clinicalAccess')} ok={doctor.clinician_approved}>
        <span data-testid="access-status">{t(!doctor.clinician_approved ? 'accessPending' : automatic ? 'accessAutomatic' : 'accessGranted')}</span>
      </Row>
      <Row label={t('clinicianId')} ok><bdi dir="ltr" data-testid="clinician-id">{doctor.username}</bdi></Row>
    </div>
  )
}

export function AccountScreen({ google }: { google?: string }) {
  const { t, errorText } = useText()
  const { doctor, refresh } = useAuth()
  const [password, setPassword] = useState('')
  const id = useId()
  const [result] = useState(google)
  useEffect(() => { if (google) { scrub({ name: 'account' }); void refresh() } }, [google, refresh])
  if (!doctor) return null
  return (
    <>
      <PageTitle title={t('accountTitle')} />
      {result === 'linked' && <Alert tone="success">{t('ok_linked')}</Alert>}
      {result && result !== 'linked' && <Alert tone="error">{errorText(result)}</Alert>}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card><Details /></Card>
        <Card>
          <h2 className="mb-2 text-xl font-bold">{t('signInMethods')}</h2>
          <Row label={t('password')} ok={doctor.has_password}>{t(doctor.has_password ? 'passwordSet' : 'passwordNotSet')}</Row>
          <Row label="Google" ok={doctor.google_linked}><span data-testid="google-status">{t(doctor.google_linked ? 'googleLinked' : 'googleNotLinked')}</span></Row>
          {!doctor.google_linked && doctor.has_password && (
            <div className="mt-3 space-y-3">
              <p className="text-sm text-muted">{t('linkGoogleNote')}</p>
              <label htmlFor={id} className="block font-semibold">{t('currentPassword')}</label>
              <PasswordInput field={{ id }} name="current_password" autoComplete="current-password" value={password} onChange={setPassword} />
              <GoogleButton intent="link" password={password} disabled={!password} />
            </div>
          )}
        </Card>
      </div>
    </>
  )
}

/** Signed in, but no clinical access yet: nothing clinical is shown or fetched. */
export function PendingScreen({ created = false }: { created?: boolean }) {
  const { t } = useText()
  const { refresh, signOut } = useAuth()
  const [busy, setBusy] = useState(false)
  const [wasCreated] = useState(created)
  useEffect(() => { if (created) scrub({ name: 'new' }) }, [created])
  return (
    <AuthLayout>
      <div className="space-y-4" data-testid="pending">
        {wasCreated && <Alert tone="success">{t('ok_created')}</Alert>}
        <h1 className="text-2xl font-bold">{t('pendingTitle')}</h1>
        <Alert tone="warning">{t('pendingNote')}</Alert>
        <Details />
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="primary" disabled={busy} data-testid="pending-check"
            onClick={async () => { setBusy(true); await refresh(); setBusy(false) }}>
            <RefreshCw aria-hidden className="size-5" />{t('pendingCheck')}
          </Button>
          <Button type="button" onClick={() => void signOut()}>
            <LogOut aria-hidden className="size-5 rtl:-scale-x-100" />{t('signOut')}
          </Button>
        </div>
      </div>
    </AuthLayout>
  )
}
