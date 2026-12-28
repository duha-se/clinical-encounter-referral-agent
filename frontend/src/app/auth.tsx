import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react'
import { api, ApiError, setCsrf, whenSignedOut } from './api/client'
import type { Doctor } from './api/types'

interface Auth {
  doctor: Doctor | null
  checking: boolean
  signIn: (username: string, password: string) => Promise<void>
  register: (body: { username: string; display_name: string; password: string; registration_code?: string }) => Promise<void>
  signOut: () => Promise<void>
}

const Context = createContext<Auth | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [doctor, setDoctor] = useState<Doctor | null>(null)
  const [checking, setChecking] = useState(true)

  useEffect(() => {
    whenSignedOut(() => setDoctor(null))
    api<{ doctor: Doctor; csrf: string }>('GET', '/auth/me')
      .then((r) => { setCsrf(r.csrf); setDoctor(r.doctor) })
      .catch(() => setDoctor(null))
      .finally(() => setChecking(false))
  }, [])

  const accept = (r: { doctor: Doctor; csrf: string }) => { setCsrf(r.csrf); setDoctor(r.doctor) }
  const signIn = useCallback(async (username: string, password: string) => {
    accept(await api('POST', '/auth/login', { username, password }))
  }, [])
  const register = useCallback(async (body: Parameters<Auth['register']>[0]) => {
    accept(await api('POST', '/auth/register', body))
  }, [])
  const signOut = useCallback(async () => {
    try { await api('POST', '/auth/logout') } catch (e) { if (!(e instanceof ApiError)) throw e }
    setCsrf('')
    setDoctor(null)
    window.location.hash = '#/patients'
  }, [])

  return <Context.Provider value={{ doctor, checking, signIn, register, signOut }}>{children}</Context.Provider>
}

export function useAuth() {
  const value = useContext(Context)
  if (!value) throw new Error('useAuth must be used inside AuthProvider')
  return value
}
