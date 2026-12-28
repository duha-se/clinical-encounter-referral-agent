import { useEffect, useState, type FormEvent } from 'react'
import { Logo } from '../../components/shell/Logo'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { languages } from '../../i18n/translations'
import { api, ApiError } from '../api/client'
import { useAuth } from '../auth'
import { useText } from '../text'
import { Alert, Field, inputClass } from '../ui'

export function AuthScreen() {
  const { t, lang, setLang, errorText } = useText()
  const { signIn, register } = useAuth()
  const [mode, setMode] = useState<'signin' | 'register'>('signin')
  const [form, setForm] = useState({ username: '', display_name: '', password: '', registration_code: '' })
  const [codeRequired, setCodeRequired] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    api<{ registration_code_required: boolean }>('GET', '/auth/config').then((r) => setCodeRequired(r.registration_code_required)).catch(() => {})
  }, [])

  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value })
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      if (mode === 'signin') await signIn(form.username, form.password)
      else await register({ username: form.username, display_name: form.display_name, password: form.password,
        ...(codeRequired ? { registration_code: form.registration_code } : {}) })
    } catch (e) {
      setError(errorText(e instanceof ApiError ? e.code : 'generic'))
    } finally {
      setBusy(false)
    }
  }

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
      <Card>
        <h1 className="mb-4 text-2xl font-bold">{t(mode === 'signin' ? 'signInTitle' : 'registerTitle')}</h1>
        <form onSubmit={submit} className="space-y-4">
          <Field label={t('username')} hint={mode === 'register' ? t('usernameHint') : undefined}>
            <input name="username" autoComplete="username" dir="ltr" required maxLength={32} value={form.username} onChange={set('username')} className={inputClass} />
          </Field>
          {mode === 'register' && (
            <Field label={t('displayName')}>
              <input name="display_name" autoComplete="name" required maxLength={80} value={form.display_name} onChange={set('display_name')} className={inputClass} />
            </Field>
          )}
          <Field label={t('password')} hint={mode === 'register' ? t('passwordHint') : undefined}>
            <input name="password" type="password" dir="ltr" required maxLength={128} autoComplete={mode === 'signin' ? 'current-password' : 'new-password'}
              value={form.password} onChange={set('password')} className={inputClass} />
          </Field>
          {mode === 'register' && codeRequired && (
            <Field label={t('registrationCode')}>
              <input name="registration_code" dir="ltr" required value={form.registration_code} onChange={set('registration_code')} className={inputClass} />
            </Field>
          )}
          {error && <Alert tone="error">{error}</Alert>}
          <Button type="submit" variant="primary" disabled={busy} className="w-full" data-testid="auth-submit">{t(mode === 'signin' ? 'signIn' : 'register')}</Button>
        </form>
        <button type="button" data-testid="auth-switch" className="mt-4 min-h-11 font-semibold text-olive underline underline-offset-4"
          onClick={() => { setMode(mode === 'signin' ? 'register' : 'signin'); setError('') }}>
          {t(mode === 'signin' ? 'needAccount' : 'haveAccount')}
        </button>
      </Card>
      <p className="text-center text-sm text-muted">{t('dataNotice')}</p>
    </main>
  )
}
