/** Sign-in, registration, password reset and email confirmation. Everything is checked again by the server; the
 * checks here only explain problems earlier and in the doctor's language. */
import { Eye, EyeOff, MailCheck } from 'lucide-react'
import { useCallback, useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { Logo } from '../../components/shell/Logo'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { languages } from '../../i18n/translations'
import { api, ApiError } from '../api/client'
import { useAuth } from '../auth'
import { go, scrub, type Route } from '../router'
import { useText, type TextKey } from '../text'
import { Alert, inputClass, Spinner } from '../ui'

const EMAIL = /^[^\s@]{1,64}@[^\s@]+\.[^\s@]+$/

/** The message for an API error, with its parameters filled in (e.g. the address to open for Google). */
export function useMessage() {
  const { errorText } = useText()
  return useCallback((e: unknown) => {
    const err = e instanceof ApiError ? e : new ApiError(0, 'generic')
    return errorText(err.code).replace('{url}', err.params.url ?? '')
  }, [errorText])
}

export function AuthLayout({ children }: { children: ReactNode }) {
  const { t, lang, setLang } = useText()
  return (
    <main id="main" className="mx-auto flex min-h-screen max-w-md flex-col justify-center gap-4 p-4">
      <div className="flex items-center justify-between">
        <span className="text-olive-dark"><Logo /></span>
        <div role="group" aria-label={t('language')} className="flex gap-1">
          {languages.map((l) => (
            <button key={l.code} type="button" lang={l.code} aria-pressed={lang === l.code} onClick={() => setLang(l.code)}
              className={`min-h-11 rounded-lg px-3 font-semibold ${lang === l.code ? 'bg-sage-soft text-olive-dark underline underline-offset-4' : 'hover:bg-oat/40'}`}>
              {l.label}
            </button>
          ))}
        </div>
      </div>
      <Card>{children}</Card>
      <p className="text-center text-sm text-muted">{t('dataNotice')}</p>
    </main>
  )
}

/** A labelled input with its hint and its own error message (announced and linked by aria-describedby). */
function FormField({ label, hint, error, children }: { label: string; hint?: string; error?: string; children: (props: { id: string; 'aria-invalid'?: true; 'aria-describedby'?: string }) => ReactNode }) {
  const id = useId()
  const described = [hint && `${id}-hint`, error && `${id}-error`].filter(Boolean).join(' ') || undefined
  return (
    <div className="space-y-1">
      <label htmlFor={id} className="block font-semibold">{label}</label>
      {children({ id, ...(error ? { 'aria-invalid': true as const } : {}), ...(described ? { 'aria-describedby': described } : {}) })}
      {hint && <p id={`${id}-hint`} className="text-sm text-muted">{hint}</p>}
      {error && <p id={`${id}-error`} className="text-sm font-semibold text-terracotta">{error}</p>}
    </div>
  )
}

export function PasswordInput({ name, value, onChange, autoComplete, field }: {
  name: string; value: string; onChange: (v: string) => void; autoComplete: string
  field: { id: string; 'aria-invalid'?: true; 'aria-describedby'?: string }
}) {
  const { t } = useText()
  const [shown, setShown] = useState(false)
  return (
    <div className="relative">
      <input {...field} name={name} type={shown ? 'text' : 'password'} dir="ltr" maxLength={128} autoComplete={autoComplete}
        value={value} onChange={(e) => onChange(e.target.value)} className={`${inputClass} pe-12`} spellCheck={false} autoCapitalize="off" />
      <button type="button" onClick={() => setShown(!shown)} aria-pressed={shown} aria-label={t(shown ? 'hidePassword' : 'showPassword')}
        aria-controls={field.id} data-testid={`toggle-${name}`}
        className="absolute inset-y-0 end-0 flex min-w-11 items-center justify-center rounded-e-lg text-muted hover:text-espresso">
        {shown ? <EyeOff aria-hidden className="size-5" /> : <Eye aria-hidden className="size-5" />}
      </button>
    </div>
  )
}

function GoogleMark() {
  return (
    <svg aria-hidden viewBox="0 0 48 48" className="size-5 shrink-0">
      <path fill="#EA4335" d="M24 9.5c3.5 0 6.6 1.2 9.1 3.6l6.8-6.8C35.8 2.4 30.3 0 24 0 14.6 0 6.6 5.4 2.6 13.2l7.9 6.2C12.4 13.7 17.7 9.5 24 9.5z" />
      <path fill="#4285F4" d="M46.1 24.5c0-1.6-.1-3.1-.4-4.5H24v9h12.4c-.5 2.9-2.1 5.3-4.6 7l7.1 5.5c4.2-3.9 7.2-9.6 7.2-17z" />
      <path fill="#FBBC05" d="M10.5 28.6c-.5-1.4-.8-3-.8-4.6s.3-3.2.8-4.6l-7.9-6.2C1 16.5 0 20.1 0 24s1 7.5 2.6 10.8l7.9-6.2z" />
      <path fill="#34A853" d="M24 48c6.5 0 11.9-2.1 15.9-5.8l-7.1-5.5c-2.2 1.5-5 2.3-8.8 2.3-6.3 0-11.6-4.2-13.5-10l-7.9 6.2C6.6 42.6 14.6 48 24 48z" />
    </svg>
  )
}

export function GoogleButton({ intent = 'login', password, disabled }: { intent?: 'login' | 'link'; password?: string; disabled?: boolean }) {
  const { t } = useText()
  const { google, config } = useAuth()
  const message = useMessage()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const enabled = !!config?.google_enabled
  return (
    <div className="space-y-2">
      <button type="button" data-testid={`google-${intent}`} disabled={!enabled || busy || disabled}
        onClick={async () => {
          setBusy(true)
          setError('')
          try { await google(intent, password) } catch (e) { setError(message(e)); setBusy(false) }
        }}
        className="flex min-h-11 w-full items-center justify-center gap-3 rounded-lg border border-muted bg-white px-4 font-semibold text-espresso hover:bg-ivory disabled:cursor-not-allowed disabled:opacity-60">
        <GoogleMark />
        {t(intent === 'link' ? 'linkGoogle' : 'continueGoogle')}
      </button>
      {error && <Alert tone="error">{error}</Alert>}
      <p className="text-sm text-muted">{enabled ? t('googleNote') : t('googleOff')}</p>
    </div>
  )
}

function Divider() {
  const { t } = useText()
  return (
    <div className="flex items-center gap-3 text-sm text-muted" role="separator">
      <span className="h-px flex-1 bg-oat" />{t('orDivider')}<span className="h-px flex-1 bg-oat" />
    </div>
  )
}

function LinkButton({ onClick, children, testid }: { onClick: () => void; children: ReactNode; testid?: string }) {
  return (
    <button type="button" onClick={onClick} data-testid={testid} className="min-h-11 font-semibold text-olive underline underline-offset-4">
      {children}
    </button>
  )
}

type Errors = Partial<Record<string, TextKey>>

function checkEmail(email: string, errors: Errors) {
  if (!email.trim()) errors.email = 'v_required'
  else if (!EMAIL.test(email.trim())) errors.email = 'v_email'
}

// ------------------------------------------------------------------ the screens
export function AuthScreen({ route }: { route: Route }) {
  const mode = route.name === 'register' ? 'register' : route.name === 'forgot' ? 'forgot' : 'signin'
  const [sent, setSent] = useState<{ kind: 'register' | 'reset'; email: string } | null>(null)
  useEffect(() => { setSent(null) }, [mode])
  if (sent) return <CheckEmail {...sent} />
  if (mode === 'register') return <Register onSent={(email) => setSent({ kind: 'register', email })} />
  if (mode === 'forgot') return <Forgot onSent={(email) => setSent({ kind: 'reset', email })} />
  return <SignIn google={route.name === 'signin' || route.name === 'new' ? (route as { google?: string }).google : undefined} />
}

function SignIn({ google }: { google?: string }) {
  const { t, errorText } = useText()
  const { signIn, config } = useAuth()
  const message = useMessage()
  const [form, setForm] = useState({ email: '', password: '' })
  const [errors, setErrors] = useState<Errors>({})
  const [error, setError] = useState(google ? errorText(google) : '')
  const [unverified, setUnverified] = useState(false)
  const [resent, setResent] = useState(false)
  const [busy, setBusy] = useState(false)
  useEffect(() => { if (google) scrub({ name: 'signin' }) }, [google])

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const found: Errors = {}
    checkEmail(form.email, found)
    if (!form.password) found.password = 'v_required'
    setErrors(found)
    if (Object.keys(found).length) return
    setBusy(true)
    setError('')
    setUnverified(false)
    try {
      await signIn(form.email.trim(), form.password)
      go({ name: 'new' })
    } catch (e) {
      setError(message(e))
      setUnverified(e instanceof ApiError && e.code === 'email_not_verified')
    } finally {
      setBusy(false)
    }
  }
  const resend = async () => {
    try { await api('POST', '/auth/resend-verification', { email: form.email.trim() }); setResent(true) } catch (e) { setError(message(e)) }
  }

  return (
    <AuthLayout>
      <h1 className="mb-4 text-2xl font-bold">{t('signInTitle')}</h1>
      <div className="space-y-4">
        <GoogleButton />
        <Divider />
        <form onSubmit={submit} noValidate className="space-y-4">
          <FormField label={t('email')} error={errors.email && t(errors.email)}>
            {(f) => <input {...f} name="email" type="email" dir="ltr" autoComplete="email" maxLength={254} value={form.email}
              onChange={(e) => setForm({ ...form, email: e.target.value })} className={inputClass} />}
          </FormField>
          <FormField label={t('password')} error={errors.password && t(errors.password)}>
            {(f) => <PasswordInput field={f} name="password" autoComplete="current-password" value={form.password} onChange={(v) => setForm({ ...form, password: v })} />}
          </FormField>
          <div className="flex justify-end">
            <LinkButton onClick={() => go({ name: 'forgot' })} testid="forgot">{t('forgotPassword')}</LinkButton>
          </div>
          {error && <Alert tone="error">{error}</Alert>}
          {unverified && (resent
            ? <Alert tone="success">{t('checkEmailRegister').replace('{email}', form.email.trim())}</Alert>
            : <Button type="button" variant="secondary" onClick={resend} className="w-full" data-testid="resend">{t('resendVerification')}</Button>)}
          <Button type="submit" variant="primary" disabled={busy} className="w-full" data-testid="auth-submit">{t('signIn')}</Button>
        </form>
        {config && !config.email_enabled && <Alert tone="warning">{t('emailOff')}</Alert>}
        <LinkButton onClick={() => go({ name: 'register' })} testid="auth-switch">{t('needAccount')}</LinkButton>
      </div>
    </AuthLayout>
  )
}

function Register({ onSent }: { onSent: (email: string) => void }) {
  const { t } = useText()
  const { register, config } = useAuth()
  const message = useMessage()
  const [form, setForm] = useState({ full_name: '', email: '', password: '', password_confirm: '', registration_code: '' })
  const [errors, setErrors] = useState<Errors>({})
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const set = (k: keyof typeof form) => (v: string) => setForm({ ...form, [k]: v })

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const found: Errors = {}
    if (form.full_name.trim().length < 2) found.full_name = 'err_display_name_invalid'
    checkEmail(form.email, found)
    if (form.password.length < 10 || form.password.length > 128) found.password = 'v_length'
    if (!form.password_confirm) found.password_confirm = 'v_required'
    else if (form.password_confirm !== form.password) found.password_confirm = 'v_mismatch'
    if (config?.registration_code_required && !form.registration_code) found.registration_code = 'v_required'
    setErrors(found)
    if (Object.keys(found).length) return
    setBusy(true)
    setError('')
    try {
      await register({ full_name: form.full_name, email: form.email.trim(), password: form.password, password_confirm: form.password_confirm,
        ...(config?.registration_code_required ? { registration_code: form.registration_code } : {}) })
      onSent(form.email.trim())
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <AuthLayout>
      <h1 className="mb-4 text-2xl font-bold">{t('registerTitle')}</h1>
      <div className="space-y-4">
        <GoogleButton />
        <Divider />
        {config && !config.email_enabled && <Alert tone="warning">{t('emailOff')}</Alert>}
        <form onSubmit={submit} noValidate className="space-y-4">
          <FormField label={t('displayName')} error={errors.full_name && t(errors.full_name)}>
            {(f) => <input {...f} name="full_name" autoComplete="name" maxLength={80} value={form.full_name} onChange={(e) => set('full_name')(e.target.value)} className={inputClass} />}
          </FormField>
          <FormField label={t('email')} hint={t('emailHint')} error={errors.email && t(errors.email)}>
            {(f) => <input {...f} name="email" type="email" dir="ltr" autoComplete="email" maxLength={254} value={form.email} onChange={(e) => set('email')(e.target.value)} className={inputClass} />}
          </FormField>
          <FormField label={t('password')} hint={t('passwordRafiqHint')} error={errors.password && t(errors.password)}>
            {(f) => <PasswordInput field={f} name="password" autoComplete="new-password" value={form.password} onChange={set('password')} />}
          </FormField>
          <FormField label={t('passwordConfirm')} error={errors.password_confirm && t(errors.password_confirm)}>
            {(f) => <PasswordInput field={f} name="password_confirm" autoComplete="new-password" value={form.password_confirm} onChange={set('password_confirm')} />}
          </FormField>
          {config?.registration_code_required && (
            <FormField label={t('registrationCode')} error={errors.registration_code && t(errors.registration_code)}>
              {(f) => <input {...f} name="registration_code" dir="ltr" value={form.registration_code} onChange={(e) => set('registration_code')(e.target.value)} className={inputClass} />}
            </FormField>
          )}
          {error && <Alert tone="error">{error}</Alert>}
          <Button type="submit" variant="primary" disabled={busy || (config ? !config.email_enabled : false)} className="w-full" data-testid="auth-submit">{t('register')}</Button>
        </form>
        <LinkButton onClick={() => go({ name: 'signin' })} testid="auth-switch">{t('haveAccount')}</LinkButton>
      </div>
    </AuthLayout>
  )
}

function Forgot({ onSent }: { onSent: (email: string) => void }) {
  const { t } = useText()
  const message = useMessage()
  const [email, setEmail] = useState('')
  const [errors, setErrors] = useState<Errors>({})
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const found: Errors = {}
    checkEmail(email, found)
    setErrors(found)
    if (Object.keys(found).length) return
    setBusy(true)
    setError('')
    try { await api('POST', '/auth/forgot-password', { email: email.trim() }); onSent(email.trim()) } catch (e) { setError(message(e)) } finally { setBusy(false) }
  }
  return (
    <AuthLayout>
      <h1 className="mb-2 text-2xl font-bold">{t('forgotTitle')}</h1>
      <p className="mb-4 text-muted">{t('forgotNote')}</p>
      <form onSubmit={submit} noValidate className="space-y-4">
        <FormField label={t('email')} error={errors.email && t(errors.email)}>
          {(f) => <input {...f} name="email" type="email" dir="ltr" autoComplete="email" maxLength={254} value={email} onChange={(e) => setEmail(e.target.value)} className={inputClass} />}
        </FormField>
        {error && <Alert tone="error">{error}</Alert>}
        <Button type="submit" variant="primary" disabled={busy} className="w-full" data-testid="forgot-submit">{t('sendLink')}</Button>
      </form>
      <LinkButton onClick={() => go({ name: 'signin' })}>{t('backToSignIn')}</LinkButton>
    </AuthLayout>
  )
}

function CheckEmail({ kind, email }: { kind: 'register' | 'reset'; email: string }) {
  const { t } = useText()
  const message = useMessage()
  const [note, setNote] = useState<{ tone: 'success' | 'error'; text: string } | null>(null)
  const again = async () => {
    try {
      await api('POST', kind === 'register' ? '/auth/resend-verification' : '/auth/forgot-password', { email })
      setNote({ tone: 'success', text: t(kind === 'register' ? 'checkEmailRegister' : 'checkEmailReset').replace('{email}', email) })
    } catch (e) { setNote({ tone: 'error', text: message(e) }) }
  }
  return (
    <AuthLayout>
      <div className="space-y-4" data-testid="check-email">
        <h1 className="flex items-center gap-2 text-2xl font-bold"><MailCheck aria-hidden className="size-7 text-olive" />{t('checkEmailTitle')}</h1>
        <p>{t(kind === 'register' ? 'checkEmailRegister' : 'checkEmailReset').replace('{email}', email)}</p>
        <p className="text-sm text-muted">{t('checkEmailSpam')}</p>
        {note && <Alert tone={note.tone}>{note.text}</Alert>}
        <Button type="button" variant="secondary" onClick={again} className="w-full">{t(kind === 'register' ? 'resendVerification' : 'sendLink')}</Button>
        <LinkButton onClick={() => go({ name: 'signin' })}>{t('backToSignIn')}</LinkButton>
      </div>
    </AuthLayout>
  )
}

export function VerifyScreen({ token }: { token: string }) {
  const { t } = useText()
  const message = useMessage()
  const [state, setState] = useState<'busy' | 'done' | string>('busy')
  const [confirmed, setConfirmed] = useState('')
  const once = useRef(false)  // a one-time link: never posted twice (StrictMode runs effects twice in development)
  useEffect(() => {
    if (once.current) return
    once.current = true
    scrub({ name: 'signin' })
    api<{ email: string }>('POST', '/auth/verify-email', { token })
      .then((r) => { setConfirmed(r.email); setState('done') }).catch((e) => setState(message(e)))
  }, [token, message])
  return (
    <AuthLayout>
      {state === 'busy' && <Spinner label={t('verifyTitle')} />}
      {state === 'done' && (
        <div className="space-y-4" data-testid="verified">
          <Alert tone="success" title={t('verifiedTitle')}>
            <p>{t('verifiedFor')} <bdi dir="ltr" className="font-semibold" data-testid="verified-email">{confirmed}</bdi></p>
            <p>{t('verifiedNote')}</p>
          </Alert>
          <Button type="button" variant="primary" onClick={() => go({ name: 'signin' })} className="w-full">{t('signIn')}</Button>
        </div>
      )}
      {state !== 'busy' && state !== 'done' && (
        <div className="space-y-4">
          <Alert tone="error">{state}</Alert>
          <LinkButton onClick={() => go({ name: 'signin' })}>{t('backToSignIn')}</LinkButton>
        </div>
      )}
    </AuthLayout>
  )
}

export function ResetScreen({ token }: { token: string }) {
  const { t } = useText()
  const message = useMessage()
  const [form, setForm] = useState({ password: '', password_confirm: '' })
  const [errors, setErrors] = useState<Errors>({})
  const [error, setError] = useState('')
  const [done, setDone] = useState(false)
  const [busy, setBusy] = useState(false)
  useEffect(() => { scrub({ name: 'signin' }) }, [])
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const found: Errors = {}
    if (form.password.length < 10 || form.password.length > 128) found.password = 'v_length'
    if (form.password_confirm !== form.password) found.password_confirm = 'v_mismatch'
    setErrors(found)
    if (Object.keys(found).length) return
    setBusy(true)
    setError('')
    try { await api('POST', '/auth/reset-password', { token, ...form }); setDone(true) } catch (e) { setError(message(e)) } finally { setBusy(false) }
  }
  return (
    <AuthLayout>
      <h1 className="mb-4 text-2xl font-bold">{t('resetTitle')}</h1>
      {done ? (
        <div className="space-y-4" data-testid="reset-done">
          <Alert tone="success">{t('resetDone')}</Alert>
          <Button type="button" variant="primary" onClick={() => go({ name: 'signin' })} className="w-full">{t('signIn')}</Button>
        </div>
      ) : (
        <form onSubmit={submit} noValidate className="space-y-4">
          <FormField label={t('newPassword')} hint={t('passwordRafiqHint')} error={errors.password && t(errors.password)}>
            {(f) => <PasswordInput field={f} name="password" autoComplete="new-password" value={form.password} onChange={(v) => setForm({ ...form, password: v })} />}
          </FormField>
          <FormField label={t('passwordConfirm')} error={errors.password_confirm && t(errors.password_confirm)}>
            {(f) => <PasswordInput field={f} name="password_confirm" autoComplete="new-password" value={form.password_confirm} onChange={(v) => setForm({ ...form, password_confirm: v })} />}
          </FormField>
          {error && <Alert tone="error">{error}</Alert>}
          <Button type="submit" variant="primary" disabled={busy} className="w-full" data-testid="reset-submit">{t('savePassword')}</Button>
          <LinkButton onClick={() => go({ name: 'forgot' })}>{t('forgotPassword')}</LinkButton>
        </form>
      )}
    </AuthLayout>
  )
}
