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
/** The test runner has no working localStorage: an in-memory one, as the browser keeps it across reloads. */
function storage(initial: Record<string, string> = {}) {
  const data = new Map(Object.entries(initial))
  const store = { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, String(v)),
    removeItem: (k: string) => void data.delete(k), clear: () => data.clear(), key: (i: number) => [...data.keys()][i] ?? null, get length() { return data.size } }
  vi.stubGlobal('localStorage', store)
  return store
}

const doctor = { id: 1, username: 'dr-0123456789', display_name: 'Dr Test', email: 'test@clinic.test', email_verified: true, clinician_approved: true, google_linked: false, has_password: true }
const config = { registration_code_required: false, email_enabled: true, google_enabled: false, public_url: 'http://localhost:3000' }
const visit = (over: object = {}) => ({
  id: 'vis_0123456789abcdef', label: 'ENC-0123-4567-89AB-CDEF', created_at: 1767000000, phase: 'new', settings: { language: 'ar', model: 'turbo', device: 'auto', segmentation: 'sentence' },
  source: null, consent: { status: null, source: null, valid: false }, staged: false, error: null, error_text: null, timing: {},
  referral_module: false, ...over,
})
// "New visit" (the landing page) asks the server for an encounter and then shows its recording step
const newVisit = {
  'POST /visits': () => ({ status: 201, body: { visit: visit() } }),
  'GET /visits/vis_0123456789abcdef': () => ({ body: { visit: visit() } }),
  'GET /samples': () => ({ body: { samples: [] } }),
}
const signedIn = { 'GET /auth/me': () => ({ body: { doctor, csrf: 'csrf-1' } }), 'GET /auth/config': () => ({ body: config }) }
const signedOut = { 'GET /auth/me': () => ({ status: 401, body: { error: 'not_signed_in' } }), 'GET /auth/config': () => ({ body: config }) }

describe('real app', () => {
  it('shows sign-in when there is no session and signs in', async () => {
    let session = false
    serve({
      'GET /auth/me': () => (session ? { body: { doctor, csrf: 'c' } } : { status: 401, body: { error: 'not_signed_in' } }),
      'GET /auth/config': () => ({ body: config }),
      'POST /auth/login': (_m, b) => (b.password === 'right password' && b.email === 'test@clinic.test' ? ((session = true), { body: { doctor, csrf: 'c' } }) : { status: 400, body: { error: 'login_failed' } }),
      ...newVisit,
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
    // straight to a new encounter: no patient to register or choose
    expect(await screen.findByRole('heading', { level: 1, name: `${text.en.encounter} ENC-0123-4567-89AB-CDEF` })).toBeTruthy()
    expect(screen.getByTestId('consent')).toBeTruthy()
    expect(screen.getByText('Dr Test')).toBeTruthy()
    expect(calls.filter((c) => c.method === 'POST' && c.path === '/visits')).toHaveLength(1)  // once, also in StrictMode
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
    serve({ ...signedOut, 'POST /auth/verify-email': (_m, b) => (posted.push(b), { body: { status: 'verified', email: 'test@clinic.test' } }) })
    render(<StrictMode><RafiqApp /></StrictMode>)
    expect(await screen.findByTestId('verified')).toBeTruthy()
    expect(screen.getByTestId('verified-email').textContent).toBe('test@clinic.test')  // which account was confirmed
    expect(posted).toEqual([{ token }])
    expect(window.location.hash).not.toContain(token)
  })

  it('opens the app at once after a Google sign-up in the academic version, without a waiting page', async () => {
    window.location.hash = '#/new?google=created'
    serve({ ...signedIn, 'GET /auth/config': () => ({ body: { ...config, clinical_approval_required: false } }), ...newVisit })
    render(<RafiqApp />)
    expect(await screen.findByText(text.ar.ok_created)).toBeTruthy()
    expect(screen.getByTestId('sidebar')).toBeTruthy()
    expect(screen.queryByTestId('pending')).toBeNull()
    await waitFor(() => expect(window.location.hash).toBe('#/visits/vis_0123456789abcdef'))
    expect(screen.getByText(text.ar.ok_created)).toBeTruthy()  // kept while the encounter opens
    window.location.hash = '#/account'
    expect((await screen.findByTestId('access-status')).textContent).toBe(text.ar.accessAutomatic)
  })

  it('shows nothing clinical to a signed-in doctor without clinical access', async () => {
    window.location.hash = '#/new'
    serve({ ...signedIn, 'GET /auth/me': () => ({ body: { doctor: { ...doctor, clinician_approved: false }, csrf: 'c' } }) })
    render(<RafiqApp />)
    expect(await screen.findByTestId('pending')).toBeTruthy()
    expect(screen.queryByTestId('sidebar')).toBeNull()
    expect(calls.some((c) => c.path.startsWith('/visits') || c.path.startsWith('/samples'))).toBe(false)
  })

  it('sends the CSRF token and the language with every change', async () => {
    window.location.hash = '#/new'
    serve({ ...signedIn, ...newVisit })
    render(<RafiqApp />)
    await screen.findByTestId('consent')
    const created = calls.find((c) => c.method === 'POST' && c.path === '/visits')!
    expect(created.headers['X-Rafiq-CSRF']).toBe('csrf-1')
    expect(created.headers['X-Rafiq-Lang']).toBe('ar')
  })

  it.each([['العربية', 'rtl'], ['עברית', 'rtl'], ['English', 'ltr']] as const)('keeps the sidebar first in a row that puts it on the right (%s)', async (label, dir) => {
    window.location.hash = '#/new'
    serve({ ...signedIn, ...newVisit })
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
    expect(screen.queryByTestId('attest')).toBeNull()  // one button, its attestation stated next to it
  })

  describe('conversation review', () => {
    const sp = (role: string, status = 'confirmed') => ({ role, proposed_role: role, status, cluster: 'A', overlap_hint: false, needs_decision: false, status_text: 's' })
    const seg = (id: string, start: number, text: string, over: object = {}) => ({
      id, start, end: start + 2, text, original_text: text, corrected: false, reviewed: false, confidence: 0.9, low_confidence: false,
      tokens: text.split(' ').map((w) => [w, null]), warnings: [], needs_attention: true, speaker: sp('doctor'), ...over,
    })
    const allergy = { id: 'w1', kind: 'allergy', severity: 'critical', blocking: true, status: 'open', text: 'penicillin', title: 'ALLERGY ITEM', explanation: 'e', suggestion: null }
    function reviewServer(segments: any[]) {
      const posted: { path: string; body: any }[] = []
      let segs = segments
      const current = () => visit({
        phase: 'review', consent: { status: 'granted', source: 'demo', valid: true },
        transcript: { segments: segs, summary: { total: segs.length, reviewed: 0, corrected: 0, open_required: 0, resolved: 0 }, approved: false, version: `v${posted.length}`, language: 'en', speakers: null },
        blockers: segs.some((s) => s.warnings.some((w: any) => w.blocking && w.status === 'open')) ? [{ code: 'open_required', text: 'ITEMS OPEN' }] : [],
      })
      serve({
        ...signedIn,
        'GET /visits/vis_0123456789abcdef': () => ({ body: { visit: current() } }),
        'GET /visits/vis_0123456789abcdef/audio': () => ({ status: 404, body: { error: 'not_found' } }),
        'POST /visits/vis_0123456789abcdef/review/edit': (_m, b) => {
          posted.push({ path: 'edit', body: b })
          segs = segs.map((s) => (s.id === b.segment_id ? { ...s, text: b.text.trim(), corrected: true, reviewed: false, tokens: b.text.trim().split(' ').map((w: string) => [w, null]) } : s))
          return { body: { visit: current(), feedback: null } }
        },
        'POST /visits/vis_0123456789abcdef/review/keep': (_m, b) => {
          posted.push({ path: 'keep', body: b })
          segs = segs.map((s) => (s.id === b.segment_id ? { ...s, warnings: s.warnings.map((w: any) => ({ ...w, status: 'confirmed' })) } : s))
          return { body: { visit: current(), feedback: null } }
        },
        'POST /visits/vis_0123456789abcdef/approve-transcript': (_m, b) => (posted.push({ path: 'approve', body: b }), { body: { visit: current(), feedback: null } }),
      })
      return posted
    }

    it('groups one speaker\'s sentences into a paragraph, autosaves edits, asks only for the safety decision and approves once', async () => {
      window.location.hash = '#/visits/vis_0123456789abcdef'
      storage()
      const posted = reviewServer([
        seg('seg_0000', 0, 'how are you'), seg('seg_0001', 2, 'any allergies'),
        seg('seg_0002', 4, 'I am allergic to penicillin', { speaker: sp('patient'), warnings: [allergy] }),
      ])
      const user = userEvent.setup()
      render(<RafiqApp />)
      await user.click(await screen.findByRole('button', { name: 'English' }))
      const groups = await screen.findAllByRole('article')
      expect(groups.map((g) => g.querySelectorAll('[data-segment]').length)).toEqual([2, 1])  // doctor (2 sentences), patient
      expect(screen.queryByText(/I listened/)).toBeNull()  // no per-segment "listened" checkbox any more
      expect(screen.queryByTestId('reset-text')).toBeNull()

      await user.click(screen.getByText('how'))  // a sentence opens for editing in place
      const box = screen.getByTestId('segment-text') as HTMLTextAreaElement
      expect(box.value).toBe('how are you')
      expect(screen.queryByTestId('reset-text')).toBeNull()  // nothing modified yet
      await user.type(box, ' today')
      expect(screen.getByTestId('save-status').dataset.state).toBe('pending')
      expect(screen.getByTestId('reset-text')).toBeTruthy()  // offered as soon as the wording differs
      await waitFor(() => expect(posted.filter((p) => p.path === 'edit')).toHaveLength(1), { timeout: 3000 })
      expect(posted[0].body).toEqual({ segment_id: 'seg_0000', text: 'how are you today' })
      await waitFor(() => expect(screen.getByTestId('save-status').dataset.state).toBe('saved'))
      expect(posted.some((p) => p.path === 'confirm')).toBe(false)  // saving is never a confirmation

      expect(screen.queryByTestId('confirm-group')).toBeNull()  // no sentence or paragraph confirmation any more
      const approveButton = screen.getByTestId('approve-transcript') as HTMLButtonElement
      expect(approveButton.disabled).toBe(true)  // the allergy item must be decided on its own first
      expect(screen.getByText('ITEMS OPEN')).toBeTruthy()
      await user.click(screen.getByText('penicillin'))
      await user.click(await screen.findByTestId('confirm-item'))
      await waitFor(() => expect(approveButton.disabled).toBe(false))
      expect(posted.some((p) => p.path === 'approve')).toBe(false)  // never approved by itself
      expect(screen.getByTestId('attestation').textContent).toBe(text.en.attest)
      await user.click(approveButton)  // one explicit approval of the whole conversation
      await waitFor(() => expect(posted.filter((p) => p.path === 'approve')).toHaveLength(1))
      expect(posted.find((p) => p.path === 'approve')!.body).toEqual({ attested: true, version: 'v2' })  // the version on screen
    })

    it('filters the conversation to highlighted items and to what must be decided', async () => {
      window.location.hash = '#/visits/vis_0123456789abcdef'
      storage()
      reviewServer([
        seg('seg_0000', 0, 'hello', { reviewed: true, needs_attention: false }),
        seg('seg_0001', 2, 'no fever', { speaker: sp('patient', 'proposed'), low_confidence: true, confidence: 0.4 }),
      ])
      const user = userEvent.setup()
      render(<RafiqApp />)
      await user.click(await screen.findByRole('button', { name: 'English' }))
      expect(await screen.findAllByRole('article')).toHaveLength(2)
      await user.click(screen.getByTestId('filter-flagged'))
      expect(screen.getAllByRole('article')).toHaveLength(1)
      await user.click(screen.getByTestId('filter-open'))
      expect(screen.getAllByRole('article').map((a) => a.dataset.group)).toEqual(['seg_0001'])
      await user.click(screen.getByTestId('filter-all'))
      expect(screen.getAllByRole('article')).toHaveLength(2)
    })
  })

  it.each(['ar', 'he', 'en'] as const)('collapses the sidebar to icons with tooltips, keeps it on the right and remembers it (%s)', async (lang) => {
    window.location.hash = '#/new'
    const store = storage()
    serve({ ...signedIn, ...newVisit })
    const user = userEvent.setup()
    const { unmount } = render(<RafiqApp />)
    await user.click(await screen.findByRole('button', { name: { ar: 'العربية', he: 'עברית', en: 'English' }[lang] }))
    await screen.findByTestId('consent')
    const sidebar = screen.getByTestId('sidebar')
    expect(sidebar.dataset.collapsed).toBe('false')
    const toggleButton = screen.getByTestId('sidebar-toggle')
    expect(toggleButton.closest('nav')).toBeNull()  // a control of the panel in its header, not a navigation row
    expect(toggleButton.parentElement!.contains(sidebar.querySelector('svg'))).toBe(true)  // next to the logo
    expect(toggleButton.querySelector('svg')).toBeTruthy()
    await user.click(screen.getByRole('button', { name: text[lang].collapseSidebar }))
    expect(sidebar.dataset.collapsed).toBe('true')
    expect(store.getItem('rafiq.sidebar')).toBe('collapsed')
    expect(screen.getByRole('button', { name: text[lang].expandSidebar }).getAttribute('aria-expanded')).toBe('false')
    // icons only on screen, the label stays the button's name (and is shown as its tooltip)
    expect(screen.getByRole('button', { name: text[lang].navVisits })).toBeTruthy()
    expect(sidebar.parentElement!.className).toContain('ltr:md:flex-row-reverse')
    expect(screen.getByRole('main').className).toContain('max-w-[100rem]')  // the workspace grows
    unmount()
    render(<RafiqApp />)  // a reload
    await screen.findByTestId('consent')
    expect(screen.getByTestId('sidebar').dataset.collapsed).toBe('true')
    await user.click(screen.getByRole('button', { name: text[lang].expandSidebar }))
    expect(store.getItem('rafiq.sidebar')).toBe('expanded')
  })

  it('reports a missing referral module instead of showing a referral', async () => {
    window.location.hash = '#/visits/vis_0123456789abcdef'
    serve({ ...signedIn, 'GET /visits/vis_0123456789abcdef': () => ({ body: { visit: visit({ phase: 'note_approved', encounter: { state: 'note_approved', note: null, referral: null, segments: [] } }) } }) })
    render(<RafiqApp />)
    expect(await screen.findByText(text.ar.referralMissingTitle)).toBeTruthy()
    expect(screen.queryByText(text.ar.requestReferral)).toBeNull()
    expect(screen.getByTestId('complete')).toBeTruthy()
  })

  it('has exactly four navigation items and lists previous visits by encounter id only', async () => {
    window.location.hash = '#/visits'
    serve({ ...signedIn, 'GET /visits': () => ({ body: { visits: [
      { id: 'vis_0123456789abcdef', label: 'ENC-0123-4567-89AB-CDEF', created_at: 1767000000, updated_at: 1767000100, phase: 'completed', source: 'upload' },
    ] } }) })
    render(<RafiqApp />)
    expect((await screen.findByTestId('encounter-id')).textContent).toBe('ENC-0123-4567-89AB-CDEF')
    const nav = screen.getByRole('navigation', { name: text.ar.mainNav })
    expect([...nav.querySelectorAll('button')].map((b) => b.textContent)).toEqual(
      [text.ar.navNew, text.ar.navVisits, text.ar.navAudit, text.ar.navAccount])
    expect(screen.getByText(text.ar.phase_completed)).toBeTruthy()
  })

  it('offers Arabic, Hebrew and English for the speech and keeps Start disabled until consent', async () => {
    window.location.hash = '#/new'
    serve({ ...signedIn, ...newVisit })
    render(<RafiqApp />)
    const language = await screen.findByTestId('language') as HTMLSelectElement
    expect([...language.options].map((o) => o.value)).toEqual(['ar', 'he', 'en'])
    expect((screen.getByTestId('start') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.queryByTestId('record-start')).toBeNull()  // no recording before consent
    expect(screen.getByText(text.ar.consentFirst)).toBeTruthy()
    expect(screen.getByTestId('source-upload')).toBeTruthy()
    expect(screen.getByTestId('source-demo')).toBeTruthy()
  })

  it('has every text in all three languages', () => {
    for (const lang of ['ar', 'he'] as const) {
      expect(Object.keys(text[lang]).sort()).toEqual(Object.keys(text.en).sort())
      expect(Object.values(text[lang]).every((v) => v.trim().length > 0)).toBe(true)
    }
  })
})
