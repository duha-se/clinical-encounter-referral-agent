import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { App } from './App'
import { ApiFailure, createClient, type ApiClient } from './api/client'
import type { Suggestions } from './api/types'
import { translations } from './i18n/translations'
import { fakeApi, MAMMO, MRI } from './test/fakeApi'

const { en } = translations
const button = (name: string | RegExp) => screen.getByRole<HTMLButtonElement>('button', { name })
const nav = () => within(screen.getByRole('navigation', { name: en.mainNav }))
const go = (user: ReturnType<typeof userEvent.setup>, name: string) => user.click(nav().getByRole('button', { name }))

async function openApi(fake = fakeApi(), user = userEvent.setup()) {
  render(<App mode="api" client={fake.client} />)
  await user.click(button('English'))
  return { fake, user }
}

/** New visit with consent -> transcript, confirm the low-confidence line -> draft -> accept the suggestion -> approve. */
async function approvedVisit(fake = fakeApi(), user = userEvent.setup()) {
  await openApi(fake, user)
  await go(user, en.navNewVisit)
  await user.click(screen.getByRole('checkbox', { name: en.consentLabel }))
  await user.click(button(en.startDemo))
  await screen.findByRole('heading', { level: 1, name: en.transcriptTitle })
  await user.click(screen.getByRole('button', { name: /Seg-002/ }))
  await user.click(button(en.confirmSegment))
  await waitFor(() => expect(button(en.continueDraft).disabled).toBe(false))
  await user.click(button(en.continueDraft))
  await user.click(await screen.findByRole('button', { name: en.createDraft }))
  await user.click(await screen.findByRole('button', { name: /Possible meniscal/ }))
  await user.click(button(en.accept))
  await waitFor(() => expect(button(en.approve).disabled).toBe(false))
  await user.click(button(en.approve))
  await screen.findByText(en.apiApproved)
  return { fake, user }
}

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('api client', () => {
  const reply = (status: number, body: unknown) => vi.fn(async () => new Response(JSON.stringify(body), { status }))

  it('calls the documented routes with JSON, the optional token and the encoded id', async () => {
    const fetchFn = reply(200, { ok: true })
    const client = createClient({ baseUrl: 'http://127.0.0.1:8000/', token: 'tok', fetchFn })
    await client.reviewSuggestion('enc_1', 2, 'rejected', 'D-1')
    const [url, init] = fetchFn.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toBe('http://127.0.0.1:8000/api/visits/enc_1/note/statements/2/review')
    expect(init.method).toBe('POST')
    expect(init.headers).toMatchObject({ 'X-Rafiq-Token': 'tok', 'Content-Type': 'application/json' })
    expect(JSON.parse(init.body as string)).toEqual({ decision: 'rejected', decided_by: 'D-1' })

    await client.searchServices('رنين الركبة')
    expect((fetchFn.mock.calls[1] as unknown as [string])[0]).toBe(`http://127.0.0.1:8000/api/services/search?q=${encodeURIComponent('رنين الركبة')}`)
  })

  it('turns a refusal into an ApiFailure that carries only the codes', async () => {
    const client = createClient({ fetchFn: reply(422, { error: 'step_rejected', reasons: ['suggestions_unreviewed'] }) })
    const failure = await client.decideNote('enc_1', 'approved', 'D-1').catch((e) => e)
    expect(failure).toBeInstanceOf(ApiFailure)
    expect(failure).toMatchObject({ status: 422, code: 'step_rejected', reasons: ['suggestions_unreviewed'] })
  })

  it('reports an unreachable server and a non-JSON answer without throwing raw errors', async () => {
    const down = createClient({ fetchFn: vi.fn(async () => { throw new TypeError('fetch failed') }) })
    expect(await down.demoAudio().catch((e) => e)).toMatchObject({ status: 0, code: 'network_error' })
    const html = createClient({ fetchFn: vi.fn(async () => new Response('<html>', { status: 502 })) })
    expect(await html.demoAudio().catch((e) => e)).toMatchObject({ status: 502, code: 'http_error' })
  })
})

describe('visit through the API', () => {
  it('needs a visit first, then starts only with consent and shows the server transcript', async () => {
    const { fake, user } = await openApi()
    await go(user, en.navTranscript)
    expect(screen.getByText(en.noVisitTitle)).toBeTruthy()

    await go(user, en.navNewVisit)
    expect(button(en.startDemo).disabled).toBe(true)
    await user.click(screen.getByRole('checkbox', { name: en.consentLabel }))
    await user.click(button(en.startDemo))
    await screen.findByRole('heading', { level: 1, name: en.transcriptTitle })
    expect(fake.startCalls).toEqual([{ audio_id: 'demo_visit', consent: true, recorded_by: 'D-4173' }])
    expect(screen.getAllByText('Patient line').length).toBeGreaterThan(0)
    expect(screen.getByText(en.speakerReadOnly)).toBeTruthy()
  })

  it('shows the server refusal as a code and does not approve', async () => {
    const fake = fakeApi({ refuseApproval: ['low_confidence_uncorrected'] })
    const { user } = await openApi(fake)
    await go(user, en.navNewVisit)
    await user.click(screen.getByRole('checkbox', { name: en.consentLabel }))
    await user.click(button(en.startDemo))
    await screen.findByRole('heading', { level: 1, name: en.transcriptTitle })
    await user.click(screen.getByRole('button', { name: /Seg-002/ }))
    await user.click(button(en.confirmSegment))
    await waitFor(() => expect(button(en.continueDraft).disabled).toBe(false))
    await user.click(button(en.continueDraft))
    await user.click(await screen.findByRole('button', { name: en.createDraft }))
    await user.click(await screen.findByRole('button', { name: /Possible meniscal/ }))
    await user.click(button(en.accept))
    await waitFor(() => expect(button(en.approve).disabled).toBe(false))
    await user.click(button(en.approve))

    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toContain('step_rejected')
    expect(alert.textContent).toContain('low_confidence_uncorrected')
    expect(screen.queryByText(en.apiApproved)).toBeNull()
  })

  it('discards the draft when a line is corrected afterwards and asks for a new one', async () => {
    const { user } = await approvedVisit()
    await go(user, en.navTranscript)
    await user.click(screen.getByRole('button', { name: /Seg-002/ }))
    await user.type(screen.getByRole('textbox', { name: en.segmentText }), ' again')
    await user.click(button(en.saveChanges))
    await waitFor(() => expect(screen.getByText(`${en.transcriptReady}`)).toBeTruthy())
    await go(user, en.navDraft)
    expect(await screen.findByText(en.draftInvalidated)).toBeTruthy()
  })

  it('lists the audit events the server returns, with the chain status', async () => {
    const { user } = await approvedVisit()
    await go(user, en.navAudit)
    expect(await screen.findByText(en.auditChainOk)).toBeTruthy()
    const rows = screen.getAllByRole('row').slice(1).map((r) => r.textContent)
    expect(rows[0]).toContain(en.evConsent)
    expect(rows[1]).toContain(en.statusRejected)
    expect(rows[2]).toContain('brand_new_event') // an unknown code is shown as it is
  })
})

describe('referral: the doctor\'s flow', () => {
  it('is locked until the server reports an approved note', async () => {
    const { user } = await openApi()
    await go(user, en.navNewVisit)
    await user.click(screen.getByRole('checkbox', { name: en.consentLabel }))
    await user.click(button(en.startDemo))
    await screen.findByRole('heading', { level: 1, name: en.transcriptTitle })
    await go(user, en.navReferral)
    expect(screen.getByText(en.rfApproveFirst)).toBeTruthy()
  })

  it('suggests the service from the plan with its MOH code and an unverified badge, and opens the code details', async () => {
    const { user } = await approvedVisit()
    await user.click(button(en.toReferral))
    const suggested = within(await screen.findByRole('region', { name: en.rfSuggestedTitle }))
    expect(await suggested.findByText('Lower extremity joints MRI')).toBeTruthy()
    expect(suggested.getByText('73721')).toBeTruthy()
    expect(suggested.getByText(en.rfUnverified)).toBeTruthy()

    await user.click(suggested.getByRole('button', { name: /Lower extremity joints MRI/ }))
    const selected = within(await screen.findByRole('region', { name: en.rfSelectedTitle }))
    const opener = await waitFor(() => {
      const b = selected.getByRole<HTMLButtonElement>('button', { name: en.rfCodeDetails })
      expect(b.disabled).toBe(false)
      return b
    })
    await user.click(opener)
    const dialog = within(screen.getByRole('dialog', { name: en.rfDialogTitle }))
    const row = (label: string) => dialog.getByRole('rowheader', { name: label }).closest('tr')!
    expect(row(en.rfMoh).textContent).toContain('73721')
    expect(row(en.rfMoh).textContent).toContain(en.rfUnverified)
    expect(row(en.rfClalit).textContent).toContain(en.rfAwaiting)
    expect(row(en.rfHospital).textContent).toContain(en.rfAwaiting)

    await user.keyboard('{Escape}')
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(document.activeElement).toBe(opener)
  })

  it('requires a Yes or No for Form 17 with no default, then shows "ready" or "go to the secretary"', async () => {
    const { fake, user } = await approvedVisit()
    await user.click(button(en.toReferral))
    await user.click(await screen.findByRole('button', { name: /Choose: Lower extremity joints MRI/ }))
    const selected = within(await screen.findByRole('region', { name: en.rfSelectedTitle }))
    const create = () => selected.getByRole<HTMLButtonElement>('button', { name: en.rfCreate })

    const yes = selected.getByRole<HTMLInputElement>('radio', { name: en.rfYes })
    const no = selected.getByRole<HTMLInputElement>('radio', { name: en.rfNo })
    expect(yes.checked).toBe(false)
    expect(no.checked).toBe(false)
    await waitFor(() => expect(selected.getByRole<HTMLButtonElement>('button', { name: en.rfCodeDetails }).disabled).toBe(false))
    expect(create().disabled).toBe(true)
    expect(selected.getByText(en.rfForm17Req)).toBeTruthy()

    await user.click(no)
    expect(create().disabled).toBe(false)
    await user.click(create())
    expect((await screen.findByRole('status', { name: '' })).textContent).toContain(en.rfReady)
    expect(fake.referralCalls).toEqual([{ service_id: 'svc_mri_knee', needs_form17: false }])
    expect(screen.queryByText(/copay|support/i)).toBeNull()
  })

  it('sends the doctor to the secretary when Form 17 is needed', async () => {
    const { fake, user } = await approvedVisit()
    await user.click(button(en.toReferral))
    await user.click(await screen.findByRole('button', { name: /Choose: Lower extremity joints MRI/ }))
    const selected = within(await screen.findByRole('region', { name: en.rfSelectedTitle }))
    await waitFor(() => expect(selected.getByRole<HTMLButtonElement>('button', { name: en.rfCodeDetails }).disabled).toBe(false))
    await user.click(selected.getByRole('radio', { name: en.rfYes }))
    await user.click(selected.getByRole('button', { name: en.rfCreate }))
    expect((await screen.findByRole('status')).textContent).toContain(en.rfGoSecretary)
    expect(screen.getByText('اطلب نموذج 17 من السكرتيرة')).toBeTruthy()
    expect(fake.referralCalls).toEqual([{ service_id: 'svc_mri_knee', needs_form17: true }])
  })

  it('can finish the visit without a referral', async () => {
    const { user } = await approvedVisit()
    await user.click(button(en.toReferral))
    await user.click(await screen.findByRole('button', { name: en.rfNoReferral }))
    expect(await screen.findByText(en.rfDone)).toBeTruthy()
  })
})

describe('referral: a price-list service', () => {
  it('shows why a plan candidate appeared, with its score and the machine-translation label, preselecting none', async () => {
    const { fake, user } = await approvedVisit()
    const real = fake.client.suggestions
    ;(fake.client as ApiClient).suggestions = async () => {
      const data: Suggestions = await real()
      data.items[0]!.suggestions.push({
        service_id: 'moh_43235', name: { ar: 'تنظير علوي', he: 'אנדוסקופיה', en: 'UGI endoscopy' }, category: '',
        candidate: true, score: 0.62, matched_term: 'gastroscopy', name_ar_source: 'machine_unreviewed',
      })
      return data
    }
    await user.click(button(en.toReferral))
    const suggested = within(await screen.findByRole('region', { name: en.rfSuggestedTitle }))
    expect(await suggested.findByText('gastroscopy')).toBeTruthy()
    expect(suggested.getByText('0.62')).toBeTruthy()
    expect(suggested.getByText(en.rfMachineName)).toBeTruthy()
    expect(screen.queryByRole('region', { name: en.rfSelectedTitle })).toBeNull()
  })

  it('labels the machine-translated name and shows the tariffs between institutions only for Form 17', async () => {
    const { fake, user } = await approvedVisit()
    const real = fake.client.createReferral
    fake.client.createReferral = async (id, body) => {
      const response = await real(id, body)
      response.encounter.referral_extras = {
        name_ar_source: 'machine_unreviewed',
        full_name: response.encounter.referral!.service.name,
        tariffs: { effective_date: '2026-12-01', price_A: 100, price_B: 200, price_C: null },
      }
      return response
    }
    await user.click(button(en.toReferral))
    await user.click(await screen.findByRole('button', { name: /Choose: Lower extremity joints MRI/ }))
    const selected = within(await screen.findByRole('region', { name: en.rfSelectedTitle }))
    await waitFor(() => expect(selected.getByRole<HTMLButtonElement>('button', { name: en.rfCodeDetails }).disabled).toBe(false))
    await user.click(selected.getByRole('radio', { name: en.rfYes }))
    await user.click(selected.getByRole('button', { name: en.rfCreate }))

    expect(await screen.findByText(en.rfMachineName)).toBeTruthy()
    const tariffs = screen.getByText(en.rfTariffs).parentElement!
    expect(tariffs.textContent).toContain('₪100')
    expect(tariffs.textContent).toContain('₪200')
    expect(tariffs.textContent).toContain(en.rfTariffMissing)
  })
})

describe('referral: search of the services catalog', () => {
  /** Real timers to get to the referral page, then fake ones so the 300 ms debounce can be measured exactly. */
  async function openSearch() {
    const ctx = await approvedVisit()
    await ctx.user.click(button(en.toReferral))
    const box = await screen.findByRole('combobox', { name: en.rfSearchLabel })
    vi.useFakeTimers()
    // Testing Library only drives fake timers when it sees a `jest` global (it does not know about vitest).
    vi.stubGlobal('jest', { advanceTimersByTime: (ms: number) => vi.advanceTimersByTime(ms) })
    const user = userEvent.setup({ delay: null }) // no timers of its own, so only the debounce is under test
    return { fake: ctx.fake, user, box }
  }
  const settle = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))

  it('waits 300 ms after the last keystroke and needs at least 2 characters', async () => {
    const { fake, user, box } = await openSearch()
    await user.type(box, 'M')
    await settle(1000)
    expect(fake.searchCalls).toEqual([])
    expect(screen.getByText(en.rfSearchHint)).toBeTruthy()

    await user.type(box, 'RI knee')
    expect(fake.searchCalls).toEqual([])
    await settle(290)
    expect(fake.searchCalls).toEqual([])
    await settle(20)
    expect(fake.searchCalls).toEqual(['MRI knee'])
  })

  it('shows loading, then the names in all three languages, category, MOH code and the unverified badge', async () => {
    const { fake, user, box } = await openSearch()
    fake.hold = true
    await user.type(box, 'MRI knee')
    await settle(300)
    expect(screen.getByText(en.rfSearching)).toBeTruthy()

    await act(async () => fake.release({ status: 'found', matches: [MRI], candidates: [], excluded: [] }))
    const results = within(screen.getByRole('listbox', { name: en.rfSearchTitle }))
    expect(results.getByText(MRI.name.en)).toBeTruthy()
    expect(results.getByText(MRI.name.ar)).toBeTruthy()
    expect(results.getByText(MRI.name.he)).toBeTruthy()
    expect(results.getByText(/Imaging/)).toBeTruthy()
    expect(results.getByText('73721')).toBeTruthy()
    expect(results.getByText(en.rfUnverified)).toBeTruthy()
    expect(screen.queryByText(en.rfSearching)).toBeNull()

    await user.click(results.getByRole('option', { name: /Lower extremity joints MRI/ }))
    await settle(0)
    expect(screen.getByRole('region', { name: en.rfSelectedTitle })).toBeTruthy()
  })

  it('finds by Arabic name or by code, and offers partial matches for the doctor to choose', async () => {
    const { fake, user, box } = await openSearch()
    await user.type(box, 'رنين الركبة')
    await settle(300)
    expect(screen.getByRole('listbox', { name: en.rfSearchTitle })).toBeTruthy()
    await user.clear(box)
    await user.type(box, '73721')
    await settle(300)
    expect(fake.searchCalls).toEqual(['رنين الركبة', '73721'])
    await user.clear(box)
    await user.type(box, 'mamm')
    await settle(300)
    const results = within(screen.getByRole('listbox', { name: en.rfSearchTitle }))
    expect(results.getByText(MAMMO.name.en)).toBeTruthy()
    expect(results.getByText(en.rfPartial)).toBeTruthy()
    expect(results.getByText(new RegExp(en.rfNoCode))).toBeTruthy() // a candidate has no code until it is chosen
  })

  it('chooses with the arrow keys and Enter, never by Enter alone, and closes with Escape', async () => {
    const { fake, user, box } = await openSearch()
    fake.hold = true
    await user.type(box, 'mri')
    await settle(300)
    await act(async () => fake.release({ status: 'candidates', matches: [], candidates: [MAMMO, MRI], excluded: [] }))
    const options = () => screen.getAllByRole('option')
    expect(box.getAttribute('aria-expanded')).toBe('true')
    expect(options().map((o) => o.getAttribute('aria-selected'))).toEqual(['false', 'false'])

    await user.keyboard('{Enter}') // nothing is highlighted, so nothing is chosen
    await settle(0)
    expect(screen.queryByRole('region', { name: en.rfSelectedTitle })).toBeNull()

    await user.keyboard('{ArrowDown}{ArrowDown}{ArrowDown}') // wraps back to the first
    expect(box.getAttribute('aria-activedescendant')).toBe(options()[0]!.id)
    await user.keyboard('{ArrowUp}')
    expect(box.getAttribute('aria-activedescendant')).toBe(options()[1]!.id)

    await user.keyboard('{Escape}')
    expect(box.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByRole('option')).toBeNull()
    expect((box as HTMLInputElement).value).toBe('mri')

    await user.keyboard('{ArrowDown}{Enter}')
    await settle(0)
    expect(box.getAttribute('aria-expanded')).toBe('false')
    const chosen = within(screen.getByRole('region', { name: en.rfSelectedTitle }))
    expect(chosen.getByText(MAMMO.name.en)).toBeTruthy()
  })

  it('highlights the matched part of the name', async () => {
    const { user, box } = await openSearch()
    await user.type(box, 'mamm')
    await settle(300)
    expect(screen.getByRole('listbox').querySelector('mark')?.textContent).toBe('Mamm')
  })

  it('says so when the guide has nothing, and shows the API reason code on an error', async () => {
    const { user, box } = await openSearch()
    await user.type(box, 'zzzz')
    await settle(300)
    expect(screen.getByText(en.rfNoResults)).toBeTruthy()

    await user.clear(box)
    await user.type(box, 'boom')
    await settle(300)
    const alert = screen.getByText('invalid_request')
    expect(alert.closest('[role="alert"]')?.textContent).toContain(en.errorCode)
    expect(screen.queryByText(en.rfNoResults)).toBeNull()
  })
})

describe('offline preview', () => {
  it('has no copay or support card', async () => {
    const user = userEvent.setup()
    render(<App mode="demo" />)
    await user.click(button('English'))
    await go(user, en.navReferral)
    expect(screen.queryByText(/copay/i)).toBeNull()
    expect(screen.queryByText(/^support$/i)).toBeNull()
  })
})
