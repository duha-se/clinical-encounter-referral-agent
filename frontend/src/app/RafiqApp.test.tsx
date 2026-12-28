/** UI logic of the real app with the network replaced at fetch(). These tests check what the screens do with the
 * backend's answers (sign-in, languages, sidebar side, consent gating, blockers). They are NOT evidence of the
 * integration itself: that is tests/test_api.py (real modules) and tests/e2e_react/e2e.mjs (real browser, real
 * Whisper, real documentation agent). */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { StrictMode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { RafiqApp } from './RafiqApp'
import { text } from './text'

type Handler = (method: string, body: any) => { status?: number; body: any }
let routes: Record<string, Handler> = {}
const calls: { method: string; path: string; headers: Record<string, string> }[] = []

function serve(r: Record<string, Handler>) {
  routes = r
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit = {}) => {
    const path = url.replace(/^\/api/, '').split('?')[0]
    const method = init.method ?? 'GET'
    calls.push({ method, path, headers: (init.headers ?? {}) as Record<string, string> })
    const key = Object.keys(routes).find((k) => new RegExp(`^${k}$`).test(`${method} ${path}`))
    const out = key ? routes[key](method, init.body ? JSON.parse(String(init.body)) : null) : { status: 404, body: { error: 'not_found' } }
    return new Response(JSON.stringify(out.body), { status: out.status ?? 200, headers: { 'content-type': 'application/json' } })
  }))
}
afterEach(() => { vi.unstubAllGlobals(); calls.length = 0 })

const doctor = { id: 1, username: 'dr-0123456789', display_name: 'Dr Test', email: 'test@clinic.test', email_verified: true, clinician_approved: true, google_linked: false, has_password: true }
const config = { registration_code_required: false, email_enabled: true, google_enabled: false, public_url: 'http://localhost:3000' }
const patient = { id: 'pt_0123456789abcdef', full_name: 'Synthetic Patient', file_number: 'F-1', birth_year: 1970, sex: null, language: 'ar', created_at: 1, visits: 0, last_visit: null }
const visit = (over: object = {}) => ({
  id: 'vis_0123456789abcdef', phase: 'new', patient, settings: { language: 'ar', model: 'turbo', device: 'auto', segmentation: 'sentence' },
  source: null, consent: { status: null, source: null, valid: false }, staged: false, error: null, error_text: null, timing: {},
  referral_module: false, ...over,
})
const signedIn = { 'GET /auth/me': () => ({ body: { doctor, csrf: 'csrf-1' } }), 'GET /auth/config': () => ({ body: config }) }
const signedOut = { 'GET /auth/me': () => ({ status: 401, body: { error: 'not_signed_in' } }), 'GET /auth/config': () => ({ body: config }) }

describe('real app', () => {
  it('shows sign-in when there is no session and signs in', async () => {
    let session = false
    serve({
      'GET /auth/me': () => (session ? { body: { doctor, csrf: 'c' } } : { status: 401, body: { error: 'not_signed_in' } }),
      'GET /auth/config': () => ({ body: config }),
      'POST /auth/login': (_m, b) => (b.password === 'right password' && b.email === 'test@clinic.test' ? ((session = true), { body: { doctor, csrf: 'c' } }) : { status: 400, body: { error: 'login_failed' } }),
      'POST /patients/search': () => ({ body: { patients: [] } }),
    })
    const user = userEvent.setup()
    render(<StrictMode><RafiqApp /></StrictMode>)
    await user.click(await screen.findByRole('button', { name: 'English' }))
    await user.type(screen.getByLabelText(text.en.email), 'test@clinic.test')
    await user.type(screen.getByLabelText(text.en.password), 'wrong')
    await user.click(screen.getByTestId('auth-submit'))
    expect(await screen.findByText(text.en.err_login_failed)).toBeTruthy()
    await user.clear(screen.getByLabelText(text.en.password))
    await user.type(screen.getByLabelText(text.en.password), 'right password')
    await user.click(screen.getByTestId('auth-submit'))
    expect(await screen.findByRole('heading', { level: 1, name: text.en.patientsTitle })).toBeTruthy()
    expect(screen.getByText('Dr Test')).toBeTruthy()
  })

  it('checks the registration form before sending it, and never signs in by registering', async () => {
    window.location.hash = '#/register'
    const sent: any[] = []
    serve({ ...signedOut, 'POST /auth/register': (_m, b) => (sent.push(b), { status: 202, body: { status: 'check_email' } }) })
    const user = userEvent.setup()
    render(<RafiqApp />)
    await user.click(await screen.findByRole('button', { name: 'English' }))
    await user.type(screen.getByLabelText(text.en.displayName), 'Dr New')
    await user.type(screen.getByLabelText(text.en.email), 'not-an-email')
    await user.type(screen.getByLabelText(text.en.password), 'synthetic pass 2026')
    await user.type(screen.getByLabelText(text.en.passwordConfirm), 'something else 2026')
    await user.click(screen.getByTestId('auth-submit'))
    expect(screen.getByText(text.en.v_email)).toBeTruthy()
    expect(screen.getByText(text.en.v_mismatch)).toBeTruthy()
    expect(screen.getByLabelText(text.en.email).getAttribute('aria-invalid')).toBe('true')
    expect(sent).toHaveLength(0)  // nothing sent while the form has problems
    await user.clear(screen.getByLabelText(text.en.email))
    await user.type(screen.getByLabelText(text.en.email), 'new@clinic.test')
    await user.clear(screen.getByLabelText(text.en.passwordConfirm))
    await user.type(screen.getByLabelText(text.en.passwordConfirm), 'synthetic pass 2026')
    await user.click(screen.getByTestId('auth-submit'))
    expect(await screen.findByTestId('check-email')).toBeTruthy()
    expect(sent[0]).toEqual({ full_name: 'Dr New', email: 'new@clinic.test', password: 'synthetic pass 2026', password_confirm: 'synthetic pass 2026' })
    expect(calls.find((c) => c.path === '/auth/register')!.headers['X-Rafiq-CSRF']).toBe('-')
  })

  it('shows and hides the password, and offers Google only when the server has it', async () => {
    window.location.hash = '#/signin'
    serve(signedOut)
    const user = userEvent.setup()
    render(<RafiqApp />)
    const input = await screen.findByLabelText(text.ar.password) as HTMLInputElement
    expect(input.type).toBe('password')
    await user.click(screen.getByRole('button', { name: text.ar.showPassword }))
    expect(input.type).toBe('text')
    await user.click(screen.getByRole('button', { name: text.ar.hidePassword }))
    expect(input.type).toBe('password')
    expect((screen.getByTestId('google-login') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByText(text.ar.googleOff)).toBeTruthy()
  })

  it('explains a Google answer that came back to the sign-in page', async () => {
    window.location.hash = '#/signin?google=google_link_required'
    serve({ ...signedOut, 'GET /auth/config': () => ({ body: { ...config, google_enabled: true } }) })
    render(<RafiqApp />)
    expect(await screen.findByText(text.ar.err_google_link_required)).toBeTruthy()
    expect((screen.getByTestId('google-login') as HTMLButtonElement).disabled).toBe(false)
    expect(window.location.hash).toBe('#/signin')  // the code is taken out of the address
  })

  it('offers to send the confirmation again when the email is not confirmed', async () => {
    window.location.hash = '#/signin'
    serve({ ...signedOut, 'POST /auth/login': () => ({ status: 403, body: { error: 'email_not_verified' } }),
      'POST /auth/resend-verification': () => ({ status: 202, body: { status: 'check_email' } }) })
    const user = userEvent.setup()
    render(<RafiqApp />)
    await user.type(await screen.findByLabelText(text.ar.email), 'test@clinic.test')
    await user.type(screen.getByLabelText(text.ar.password), 'synthetic pass 2026')
    await user.click(screen.getByTestId('auth-submit'))
    expect(await screen.findByText(text.ar.err_email_not_verified)).toBeTruthy()
    await user.click(screen.getByTestId('resend'))
    await waitFor(() => expect(calls.some((c) => c.path === '/auth/resend-verification')).toBe(true))
  })

  it('confirms an email link once and removes the token from the address', async () => {
    const token = 'A'.repeat(43)
    window.location.hash = `#/verify/${token}`
    const posted: any[] = []
    serve({ ...signedOut, 'POST /auth/verify-email': (_m, b) => (posted.push(b), { body: { status: 'verified' } }) })
    render(<StrictMode><RafiqApp /></StrictMode>)
    expect(await screen.findByTestId('verified')).toBeTruthy()
    expect(posted).toEqual([{ token }])
    expect(window.location.hash).not.toContain(token)
  })

  it('shows nothing clinical to a signed-in doctor without clinical access', async () => {
    window.location.hash = '#/patients'
    serve({ ...signedIn, 'GET /auth/me': () => ({ body: { doctor: { ...doctor, clinician_approved: false }, csrf: 'c' } }) })
    render(<RafiqApp />)
    expect(await screen.findByTestId('pending')).toBeTruthy()
    expect(screen.queryByTestId('sidebar')).toBeNull()
    expect(calls.some((c) => c.path.startsWith('/patients') || c.path.startsWith('/visits'))).toBe(false)
  })

  it('sends the CSRF token and the language with every change', async () => {
    serve({ ...signedIn, 'POST /patients/search': () => ({ body: { patients: [patient] } }) })
    render(<RafiqApp />)
    await screen.findByText('Synthetic Patient')
    const search = calls.find((c) => c.path === '/patients/search')!
    expect(search.headers['X-Rafiq-CSRF']).toBe('csrf-1')
    expect(search.headers['X-Rafiq-Lang']).toBe('ar')
  })

  it.each([['العربية', 'rtl'], ['עברית', 'rtl'], ['English', 'ltr']] as const)('keeps the sidebar first in a row that puts it on the right (%s)', async (label, dir) => {
    serve({ ...signedIn, 'POST /patients/search': () => ({ body: { patients: [] } }) })
    const user = userEvent.setup()
    render(<RafiqApp />)
    await user.click(await screen.findByRole('button', { name: label }))
    expect(document.documentElement.dir).toBe(dir)
    const frame = screen.getByTestId('sidebar').parentElement!
    expect(frame.firstElementChild?.nextElementSibling).toBe(screen.getByTestId('sidebar'))  // after the skip link
    expect(frame.className).toContain('md:flex-row')
    expect(frame.className).toContain('ltr:md:flex-row-reverse')  // in LTR the row is reversed: still on the right
  })

  it('does not offer transcription before consent, and asks the server for it', async () => {
    window.location.hash = '#/visits/vis_0123456789abcdef'
    let current = visit()
    serve({
      ...signedIn,
      'GET /visits/vis_0123456789abcdef': () => ({ body: { visit: current } }),
      'GET /samples': () => ({ body: { samples: [{ id: 'visit_001', language: 'ar', origin: 'synthetic_voice', duration: 49.6, title: 'سعال', credit: null }] } }),
      'POST /visits/vis_0123456789abcdef/consent': (_m, b) => ((current = visit({ source: b.source, consent: { status: 'granted', source: b.source, valid: true } })), { body: { visit: current, feedback: null } }),
    })
    const user = userEvent.setup()
    render(<RafiqApp />)
    await user.click(await screen.findByTestId('source-demo'))
    expect((await screen.findByTestId('start') as HTMLButtonElement).disabled).toBe(true)
    await user.click(screen.getByTestId('consent'))
    await waitFor(() => expect((screen.getByTestId('start') as HTMLButtonElement).disabled).toBe(false))
    expect(calls.some((c) => c.method === 'POST' && c.path.endsWith('/consent'))).toBe(true)
  })

  it('shows the server blockers and keeps approval locked', async () => {
    window.location.hash = '#/visits/vis_0123456789abcdef'
    serve({
      ...signedIn,
      'GET /visits/vis_0123456789abcdef': () => ({ body: { visit: visit({
        phase: 'review', consent: { status: 'granted', source: 'demo', valid: true },
        transcript: { segments: [{ id: 'seg_0000', start: 0, end: 2, text: 'نص', original_text: 'نص', corrected: false, reviewed: false, confidence: 0.4, low_confidence: true, tokens: [['نص', null]], warnings: [], needs_attention: true, speaker: null }],
          summary: { total: 1, reviewed: 0, corrected: 0, open_required: 0, resolved: 0 }, approved: false, language: 'ar', speakers: null },
        blockers: [{ code: 'unreviewed', text: 'BLOCKER FROM SERVER' }],
      }) } }),
    })
    render(<RafiqApp />)
    expect(await screen.findByText('BLOCKER FROM SERVER')).toBeTruthy()
    expect((screen.getByTestId('approve-transcript') as HTMLButtonElement).disabled).toBe(true)
    expect((screen.getByTestId('attest') as HTMLInputElement).disabled).toBe(true)
  })

  it('reports a missing referral module instead of showing a referral', async () => {
    window.location.hash = '#/visits/vis_0123456789abcdef'
    serve({ ...signedIn, 'GET /visits/vis_0123456789abcdef': () => ({ body: { visit: visit({ phase: 'note_approved', encounter: { state: 'note_approved', note: null, referral: null, segments: [] } }) } }) })
    render(<RafiqApp />)
    expect(await screen.findByText(text.ar.referralMissingTitle)).toBeTruthy()
    expect(screen.queryByText(text.ar.requestReferral)).toBeNull()
    expect(screen.getByTestId('complete')).toBeTruthy()
  })

  it('has every text in all three languages', () => {
    for (const lang of ['ar', 'he'] as const) {
      expect(Object.keys(text[lang]).sort()).toEqual(Object.keys(text.en).sort())
      expect(Object.values(text[lang]).every((v) => v.trim().length > 0)).toBe(true)
    }
  })
})
