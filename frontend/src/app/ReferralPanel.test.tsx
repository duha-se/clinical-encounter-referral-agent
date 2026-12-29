/** The service search of the referral panel, with the network replaced at fetch() (like RafiqApp.test.tsx). The data
 * is synthetic. It does not test the search itself: that is tests/test_services_search.py. */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { RafiqApp } from './RafiqApp'
import { text } from './text'

const calls: string[] = []
const sent: unknown[] = []
const excluded = { id: 'moh_00003', name_ar: 'خدمة ثالثة', name_en: 'Third service', name_he: 'שירות שלישי', name_ar_source: 'machine_unreviewed' }
const service = (id: string, code: string, source = 'machine_unreviewed') => ({ id, code, name_ar: `خدمة ${code}`, name_en: `Service ${code}`, name_he: `שירות ${code}`, name_ar_source: source })
const curated = service('svc_one', '00001', 'team_manual')
const listed = service('moh_00002', '00002')
const doctor = { id: 1, username: 'dr-0123456789', display_name: 'Dr Test', email: 'test@clinic.test', email_verified: true, clinician_approved: true, google_linked: false, has_password: true }
const visit = { id: 'vis_0123456789abcdef', label: 'ENC-0123-4567-89AB-CDEF', created_at: 1767000000, phase: 'note_approved', settings: { language: 'ar', model: 'turbo', device: 'auto', segmentation: 'sentence' },
  source: null, consent: { status: null, source: null, valid: false }, staged: false, error: null, error_text: null, timing: {}, referral_module: false,
  encounter: { state: 'note_approved', note: null, referral: null, segments: [] } }

function serve(results: object[], status = 'found', left: object[] = [], referral: object | null = null, plan: object[] = []) {
  let shown: object = referral === null ? visit : { ...visit, referral_module: true }
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit = {}) => {
    calls.push(url)
    if (url.endsWith('/referral') && init.method === 'POST') {
      sent.push(JSON.parse(String(init.body)))
      shown = { ...visit, referral_module: true, phase: 'referral_ready', encounter: { ...visit.encounter, state: 'referral_ready', referral } }
    }
    const path = url.replace(/^\/api/, '').split('?')[0]
    const body = path === '/auth/me' ? { doctor, csrf: 'c' }
      : path === '/auth/config' ? { registration_code_required: false, email_enabled: true, google_enabled: false, public_url: 'http://localhost:3000' }
      : path === `/visits/${visit.id}/referral/suggestions` ? { items: plan }
      : path === '/services/search' ? { status, results, excluded: left }
      : path === '/services/moh_00002' ? { ...listed, price_A: 150, price_B: 0, price_C: null }
      : { visit: shown, ok: true, reasons: [] }
    return new Response(JSON.stringify(body), { headers: { 'content-type': 'application/json' } })
  }))
}
afterEach(() => { vi.unstubAllGlobals(); calls.length = 0; sent.length = 0 })
const stored = (needs_form17: boolean, extra: object = {}) => ({ needs_form17, next_step: needs_form17 ? 'secretary' : 'referral_ready',
  service: { name: { ar: 'خدمة 00002', en: 'Service 00002', he: 'שירות 00002' }, codes: [{ authority: 'moh', code: '00002' }], locations: [], name_ar_source: 'machine_unreviewed' },
  copay: { amount: null, currency: 'ILS', exempt: null }, patient_card: { where_to_book: 'عند السكرتيرة' }, ...extra })

async function open() {
  window.location.hash = '#/visits/vis_0123456789abcdef'
  const user = userEvent.setup()
  render(<RafiqApp />)
  const input = await screen.findByLabelText(new RegExp(text.ar.serviceSearch))
  return { user, input }
}
const searches = () => calls.filter((u) => u.startsWith('/api/services/search'))

describe('service search in the referral panel', () => {
  it('searches from two characters, once, and selects nothing by itself', async () => {
    serve([curated, listed])
    const { user, input } = await open()
    await user.type(input, 'a')
    await new Promise((r) => setTimeout(r, 450))
    expect(searches()).toHaveLength(0)
    await user.type(input, 'bc')
    expect(await screen.findByText('Service 00002')).toBeTruthy()
    expect(searches()).toEqual(['/api/services/search?q=abc'])  // debounced
    expect(screen.getAllByText(text.ar.serviceMachine)).toHaveLength(1)  // not on the curated one
    expect(screen.getByText('שירות 00001')).toBeTruthy()
    expect(screen.queryByText(text.ar.form17Question)).toBeNull()
    expect(screen.getByTestId('complete')).toBeTruthy()
  })

  it('asks about Form 17 without a default, and "no" shows no tariffs', async () => {
    serve([listed])
    const { user, input } = await open()
    await user.type(input, 'ab')
    await user.click(await screen.findByRole('button', { name: `${text.ar.serviceChoose} 00002` }))
    const yes = screen.getByRole('button', { name: text.ar.yes })
    const no = screen.getByRole('button', { name: text.ar.no })
    expect([yes, no].map((b) => b.getAttribute('aria-pressed'))).toEqual(['false', 'false'])
    expect(screen.queryByText(text.ar.serviceReady)).toBeNull()
    await user.click(no)
    expect(screen.queryByTestId('tariff-A')).toBeNull()
    expect(calls.some((u) => u.includes('tariffs=true'))).toBe(false)
  })

  it('shows the three tariffs as rates between institutions, never "0 ₪", then sends to the secretary', async () => {
    serve([listed])
    const { user, input } = await open()
    await user.type(input, 'ab')
    await user.click(await screen.findByRole('button', { name: `${text.ar.serviceChoose} 00002` }))
    await user.click(screen.getByRole('button', { name: text.ar.yes }))
    await waitFor(() => expect(screen.getByTestId('tariff-A').textContent).toContain('150 ₪'))
    expect(screen.getByTestId('tariff-B').textContent).toContain(text.ar.tariffNone)
    expect(screen.getByTestId('tariff-C').textContent).toContain(text.ar.tariffMissing)
    expect(screen.getByTestId('service-search').textContent).not.toMatch(/(^|[^0-9])0 ₪/)
    expect(screen.getByText(text.ar.tariffsNote)).toBeTruthy()
    expect(screen.getByText(text.ar.serviceSecretary)).toBeTruthy()
    expect(screen.queryByText(text.ar.requestReferral)).toBeNull()  // no referral module: nothing to send
  })

  it('sends the code and the answer only after both are given, then shows "ready"', async () => {
    serve([listed], 'found', [], stored(false))
    const { user, input } = await open()
    expect(screen.queryByText(text.ar.requestReferral)).toBeNull()  // nothing chosen yet
    await user.type(input, 'ab')
    await user.click(await screen.findByRole('button', { name: `${text.ar.serviceChoose} 00002` }))
    const create = () => screen.getByRole('button', { name: text.ar.requestReferral }) as HTMLButtonElement
    expect(create().disabled).toBe(true)
    await user.click(screen.getByRole('button', { name: text.ar.no }))
    await user.click(create())
    expect(await screen.findByText(text.ar.serviceReady)).toBeTruthy()
    expect(sent).toEqual([{ service_code: '00002', needs_form17: false }])
    expect(screen.queryByTestId('tariff-A')).toBeNull()
    expect(screen.queryByTestId('service-search')).toBeNull()
  })

  it('shows the stored tariffs and the secretary step', async () => {
    serve([listed], 'found', [], stored(true, { tariffs: { price_A: 150, price_B: 0, price_C: null } }))
    const { user, input } = await open()
    await user.type(input, 'ab')
    await user.click(await screen.findByRole('button', { name: `${text.ar.serviceChoose} 00002` }))
    await user.click(screen.getByRole('button', { name: text.ar.yes }))
    await user.click(screen.getByRole('button', { name: text.ar.requestReferral }))
    await waitFor(() => expect(screen.queryByTestId('service-search')).toBeNull())
    expect(screen.getByTestId('tariff-A').textContent).toContain('150 ₪')
    expect(screen.getByTestId('tariff-B').textContent).toContain(text.ar.tariffNone)
    expect(screen.getByTestId('tariff-C').textContent).toContain(text.ar.tariffMissing)
    expect(screen.getByText(text.ar.serviceSecretary)).toBeTruthy()
  })

  it('says clearly that nothing was found, lists what was left out without a code, and lets the visit go on', async () => {
    serve([], 'needs_review', [excluded])
    const { user, input } = await open()
    await user.type(input, 'zz')
    expect(await screen.findByText(text.ar.serviceNone)).toBeTruthy()
    expect(screen.getByText('Third service')).toBeTruthy()
    expect(screen.queryByRole('button', { name: new RegExp(`^${text.ar.serviceChoose}`) })).toBeNull()
    expect((screen.getByTestId('complete') as HTMLButtonElement).disabled).toBe(false)
  })
})

const planned = (statement_id: number, sentence: string, candidates: object[], needs_review: object[] = []) => ({ statement_id, text: sentence, candidates, needs_review })

describe('suggestions from the plan', () => {
  it('lists each sentence with its own candidates, chooses nothing, and a press goes on to Form 17', async () => {
    serve([], 'found', [], stored(false), [
      { ...planned(2, 'first request', [{ ...curated, matched_term: 'knee' }]), said: ['كلام الدكتور'] },
      planned(3, 'second request', [{ ...listed, matched_term: '' }]),
    ])
    const { user } = await open()
    const first = await screen.findByTestId('plan-statement-2')
    expect(first.textContent).toContain('first request')
    expect(first.textContent).toContain('كلام الدكتور')
    expect(first.textContent).toContain('00001')
    expect(first.textContent).toContain(`${text.ar.planMatched} knee`)
    expect(first.textContent).not.toContain(text.ar.serviceMachine)
    const second = screen.getByTestId('plan-statement-3')
    expect(second.textContent).toContain('00002')
    expect(second.textContent).toContain(text.ar.serviceMachine)
    expect(second.textContent).toContain(text.ar.planSimilar)
    expect(screen.queryByText(text.ar.form17Question)).toBeNull()  // nothing chosen by itself
    expect(sent).toHaveLength(0)
    await user.click(screen.getByTestId('suggestion-moh_00002'))
    expect(screen.getByText(text.ar.form17Question)).toBeTruthy()
    expect((screen.getByRole('button', { name: text.ar.requestReferral }) as HTMLButtonElement).disabled).toBe(true)
    await user.click(screen.getByRole('button', { name: text.ar.no }))
    await user.click(screen.getByRole('button', { name: text.ar.requestReferral }))
    expect(await screen.findByText(text.ar.serviceReady)).toBeTruthy()
    expect(sent).toEqual([{ service_code: '00002', needs_form17: false }])
  })

  it('shows a conflicting service with its reason and no way to choose it', async () => {
    serve([], 'found', [], null, [planned(2, 'no contrast here', [], [{ ...excluded, reason_code: 'contrast_conflict' }])])
    await open()
    const item = await screen.findByTestId('plan-statement-2')
    expect(item.textContent).toContain(text.ar.planReviewContrast)
    expect(item.textContent).toContain('Third service')
    expect(item.querySelector('button')).toBeNull()
  })

  it('says when the plan gives nothing and keeps the manual search', async () => {
    serve([], 'found', [], null, [planned(2, 'rest at home', [])])
    const { input } = await open()
    expect(await screen.findByText(text.ar.planNone)).toBeTruthy()
    expect(input).toBeTruthy()
  })
})
