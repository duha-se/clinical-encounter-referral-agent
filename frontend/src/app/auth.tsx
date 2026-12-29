import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react'
import { api, ApiError, setCsrf, whenSignedOut } from './api/client'
import type { AuthConfig, Doctor } from './api/types'

export interface RegisterBody { full_name: string; email: string; password: string; password_confirm: string; registration_code?: string }

interface Auth {
  doctor: Doctor | null
  checking: boolean
  config: AuthConfig | null
  signIn: (email: string, password: string) => Promise<void>
  register: (body: RegisterBody) => Promise<void>
  /** Continue with Google: the server prepares state, nonce and PKCE, then the browser goes to Google. */
  google: (intent: 'login' | 'link', password?: string) => Promise<void>
  refresh: () => Promise<void>
  signOut: () => Promise<void>
}

const Context = createContext<Auth | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [doctor, setDoctor] = useState<Doctor | null>(null)
  const [checking, setChecking] = useState(true)
  const [config, setConfig] = useState<AuthConfig | null>(null)

  const refresh = useCallback(async () => {
    try {
      const r = await api<{ doctor: Doctor; csrf: string }>('GET', '/auth/me')
      setCsrf(r.csrf)
      setDoctor(r.doctor)
    } catch {
      setCsrf('')
      setDoctor(null)
    }
  }, [])

  useEffect(() => {
    whenSignedOut(() => setDoctor(null))
    api<AuthConfig>('GET', '/auth/config').then(setConfig).catch(() => setConfig(null))
    void refresh().finally(() => setChecking(false))
  }, [refresh])

  const signIn = useCallback(async (email: string, password: string) => {
    const r = await api<{ doctor: Doctor; csrf: string }>('POST', '/auth/login', { email, password })
    setCsrf(r.csrf)
    setDoctor(r.doctor)
  }, [])
  const register = useCallback(async (body: RegisterBody) => { await api('POST', '/auth/register', body) }, [])
  const google = useCallback(async (intent: 'login' | 'link', password?: string) => {
    const r = await api<{ url: string }>('POST', '/auth/google/start', { intent, ...(password ? { password } : {}) })
    window.location.assign(r.url)
  }, [])
  const signOut = useCallback(async () => {
    try { await api('POST', '/auth/logout') } catch (e) { if (!(e instanceof ApiError)) throw e }
    setCsrf('')
    setDoctor(null)
    window.location.hash = '#/signin'
  }, [])

  return <Context.Provider value={{ doctor, checking, config, signIn, register, google, refresh, signOut }}>{children}</Context.Provider>
}

export function useAuth() {
  const value = useContext(Context)
  if (!value) throw new Error('useAuth must be used inside AuthProvider')
  return value
}
