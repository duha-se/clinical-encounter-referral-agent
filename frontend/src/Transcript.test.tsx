import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { App } from './App'
import { translations } from './i18n/translations'

const { ar, he, en } = translations

const button = (name: string | RegExp) => screen.getByRole<HTMLButtonElement>('button', { name })
const heading = () => screen.getByRole('heading', { level: 1 }).textContent
const nav = () => within(screen.getByRole('navigation', { name: en.mainNav }))

async function openTranscript() {
  const user = userEvent.setup()
  render(<App />)
  await user.click(button('English'))
  await user.click(nav().getByRole('button', { name: en.navTranscript }))
  return user
}

describe('navigation', () => {
  it('moves between the two screens and marks the active one', async () => {
    const user = await openTranscript()
    expect(heading()).toBe(en.transcriptTitle)
    expect(window.location.hash).toBe('#/transcript')
    expect(nav().getByRole('button', { name: en.navTranscript }).getAttribute('aria-current')).toBe('page')
    expect(nav().getByRole<HTMLButtonElement>('button', { name: new RegExp(en.navReferral) }).disabled).toBe(true)

    await user.click(nav().getByRole('button', { name: en.navDraft }))
    expect(heading()).toBe(en.title)
    await user.click(button(en.back))
    expect(heading()).toBe(en.transcriptTitle)
  })

  it('keeps the screen while the language changes', async () => {
    const user = await openTranscript()
    for (const [label, catalog] of [['العربية', ar], ['עברית', he], ['English', en]] as const) {
      await user.click(button(label))
      expect(heading()).toBe(catalog.transcriptTitle)
      expect(screen.getByText(catalog.noAudio)).toBeTruthy()
    }
  })
})

describe('transcript review gate', () => {
  it('blocks Continue until the low-confidence line is confirmed', async () => {
    const user = await openTranscript()
    expect(button(en.continueDraft).disabled).toBe(true)
    expect(screen.getByText(`${en.pendingCount}: 1`)).toBeTruthy()

    await user.click(button(en.confirmSegment))
    expect(button(en.continueDraft).disabled).toBe(false)
    await user.click(button(en.continueDraft))
    expect(heading()).toBe(en.title)
    expect(screen.queryByText(en.notRegenerated)).toBeNull()
  })

  it('blocks Continue for unsaved text and for an unknown speaker', async () => {
    const user = await openTranscript()
    await user.click(button(en.confirmSegment))
    await user.selectOptions(screen.getByRole('combobox', { name: en.speaker }), 'unknown')
    expect(button(en.continueDraft).disabled).toBe(true)
    await user.click(button(en.saveChanges))
    expect(screen.getByText(`${en.pendingCount}: 1`)).toBeTruthy()
  })

  it('shows a correction as evidence and blocks approval of the stale draft', async () => {
    const user = await openTranscript()
    await user.click(button(/Seg-002/))
    const box = screen.getByRole('textbox', { name: en.segmentText })
    await user.clear(box)
    await user.type(box, 'My left knee hurts.')
    await user.click(button(en.saveChanges))
    await user.click(nav().getByRole('button', { name: en.navDraft }))

    expect(within(screen.getByRole('region', { name: en.evidence })).getByText(/My left knee hurts/)).toBeTruthy()
    expect(screen.getByText(en.notRegenerated)).toBeTruthy()
    await user.click(button(en.review))
    await user.click(button(en.accept))
    expect(button(en.approve).disabled).toBe(true)
    expect(screen.getByText(en.draftStale)).toBeTruthy()
  })
})
