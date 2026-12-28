import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { StrictMode } from 'react'
import { describe, expect, it } from 'vitest'
import { App } from './App'
import { translations } from './i18n/translations'

const { ar, he, en } = translations

const button = (name: string | RegExp) => screen.getByRole<HTMLButtonElement>('button', { name })
const heading = () => screen.getByRole('heading', { level: 1 }).textContent
const nav = () => within(screen.getByRole('navigation', { name: en.mainNav }))

async function open() {
  const user = userEvent.setup()
  render(<StrictMode><App /></StrictMode>)
  await user.click(button('English'))
  const go = (name: string) => user.click(nav().getByRole('button', { name }))
  return { user, go }
}

type User = Awaited<ReturnType<typeof open>>['user']

async function approveDraft(user: User) {
  await user.click(button(en.review))
  await user.click(button(en.accept))
  await user.click(button(en.approve))
}

const routes = [
  ['new', 'navNewVisit', 'newVisitTitle'],
  ['referral', 'navReferral', 'referralTitle'],
  ['audit', 'navAudit', 'auditTitle'],
] as const

describe.each(routes)('route #/%s', (hash, navKey, titleKey) => {
  it('is reachable, marked active and translated', async () => {
    const { user, go } = await open()
    await go(en[navKey])
    expect(window.location.hash).toBe(`#/${hash}`)
    expect(nav().getByRole('button', { name: en[navKey] }).getAttribute('aria-current')).toBe('page')

    for (const [label, catalog, dir] of [['العربية', ar, 'rtl'], ['עברית', he, 'rtl'], ['English', en, 'ltr']] as const) {
      await user.click(button(label))
      expect(heading()).toBe(catalog[titleKey])
      expect(document.documentElement.dir).toBe(dir)
    }
  })

  it('opens directly from its hash', async () => {
    window.history.replaceState(null, '', `#/${hash}`)
    await open()
    expect(heading()).toBe(en[titleKey])
  })
})

describe('new visit', () => {
  it('needs consent, and confirms before clearing earlier work', async () => {
    const { user, go } = await open()
    await go(en.navNewVisit)
    const start = () => button(en.startDemo)
    expect(start().disabled).toBe(true)

    await user.click(screen.getByRole('checkbox', { name: en.consentLabel }))
    await user.click(start())
    expect(heading()).toBe(en.transcriptTitle)
    await user.click(button(en.confirmSegment))

    await go(en.navNewVisit)
    expect(start().disabled).toBe(true)
    await user.click(screen.getByRole('checkbox', { name: en.consentLabel }))
    await user.click(start())
    expect(screen.getByRole('alert').textContent).toContain(en.resetWarning)
    await user.click(button(en.resetStart))
    expect(screen.getByText(`${en.pendingCount}: 1`)).toBeTruthy()

    await go(en.navAudit)
    expect(screen.getAllByRole('row')).toHaveLength(2) // header and the new consent only
  })
})

describe('referral', () => {
  it('is locked until the draft is demo-approved and invents no service', async () => {
    const { user, go } = await open()
    await go(en.navReferral)
    expect(screen.getByText(en.refNeedsApproval)).toBeTruthy()
    expect(screen.queryByText(en.refNoServiceTitle)).toBeNull()

    await user.click(button(en.backToDraft))
    await approveDraft(user)
    await user.click(button(en.toReferral))
    expect(screen.getByText(en.refNoServiceTitle)).toBeTruthy()
    expect(screen.queryByText(en.refNeedsApproval)).toBeNull()
  })

  it('locks again when a cited line changes after approval', async () => {
    const { user, go } = await open()
    await approveDraft(user)
    await go(en.navTranscript)
    await user.click(button(/Seg-002/))
    await user.type(screen.getByRole('textbox', { name: en.segmentText }), ' Also at night.')
    await user.click(button(en.saveChanges))

    await go(en.navReferral)
    expect(screen.getByText(en.draftStale)).toBeTruthy()
    expect(screen.queryByText(en.refNoServiceTitle)).toBeNull()
    await go(en.navAudit)
    expect(screen.getByText(en.evInvalidated)).toBeTruthy()
  })
})

describe('demo activity log', () => {
  it('starts empty, then lists real interactions once each without clinical text', async () => {
    const { user, go } = await open()
    await go(en.navAudit)
    expect(screen.getByText(en.auditEmpty)).toBeTruthy()

    await go(en.navDraft)
    await approveDraft(user)
    await user.click(button(en.toReferral))
    await go(en.navDraft)
    await go(en.navReferral)
    await go(en.navAudit)

    const rows = screen.getAllByRole('row').slice(1).map((row) => row.textContent)
    expect(rows).toHaveLength(3)
    expect(rows[0]).toContain(en.statusAccepted)
    expect(rows[1]).toContain(en.evApproved)
    expect(rows[1]).toContain('Seg-002')
    expect(rows[2]).toContain(en.evReferral)
    expect(screen.getByRole('table').textContent).not.toMatch(/knee|pain/i)
  })
})
