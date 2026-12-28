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

const doctor = { id: 1, username: 'dr.test', display_name: 'Dr Test' }
const patient = { id: 'pt_0123456789abcdef', full_name: 'Synthetic Patient', file_number: 'F-1', birth_year: 1970, sex: null, language: 'ar', created_at: 1, visits: 0, last_visit: null }
const visit = (over: object = {}) => ({
  id: 'vis_0123456789abcdef', phase: 'new', patient, settings: { language: 'ar', model: 'turbo', device: 'auto', segmentation: 'sentence' },
  source: null, consent: { status: null, source: null, valid: false }, staged: false, error: null, error_text: null, timing: {},
  referral_module: false, ...over,
})
const signedIn = { 'GET /auth/me': () => ({ body: { doctor, csrf: 'csrf-1' } }) }

describe('real app', () => {
  it('shows sign-in when there is no session and signs in', async () => {
    let session = false
    serve({
      'GET /auth/me': () => (session ? { body: { doctor, csrf: 'c' } } : { status: 401, body: { error: 'not_signed_in' } }),
      'GET /auth/config': () => ({ body: { registration_code_required: false } }),
      'POST /auth/login': (_m, b) => (b.password === 'right password' ? ((session = true), { body: { doctor, csrf: 'c' } }) : { status: 400, body: { error: 'login_failed' } }),
      'POST /patients/search': () => ({ body: { patients: [] } }),
    })
    const user = userEvent.setup()
    render(<StrictMode><RafiqApp /></StrictMode>)
    await user.click(await screen.findByRole('button', { name: 'English' }))
    await user.type(screen.getByLabelText(text.en.username), 'dr.test')
    await user.type(screen.getByLabelText(text.en.password), 'wrong')
    await user.click(screen.getByTestId('auth-submit'))
    expect(await screen.findByText(text.en.err_login_failed)).toBeTruthy()
    await user.clear(screen.getByLabelText(text.en.password))
    await user.type(screen.getByLabelText(text.en.password), 'right password')
    await user.click(screen.getByTestId('auth-submit'))
    expect(await screen.findByRole('heading', { level: 1, name: text.en.patientsTitle })).toBeTruthy()
    expect(screen.getByText('Dr Test')).toBeTruthy()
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
