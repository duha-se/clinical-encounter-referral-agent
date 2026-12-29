import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { App } from './App'
import { translations } from './i18n/translations'

const { ar, he, en } = translations

async function renderInEnglish() {
  const user = userEvent.setup()
  render(<App />)
  await user.click(screen.getByRole('button', { name: 'English' }))
  return user
}

const approveButton = () => screen.getByRole<HTMLButtonElement>('button', { name: en.approve })
const evidence = () => within(screen.getByRole('region', { name: en.evidence }))

describe('language toggle', () => {
  it('translates the screen and updates html lang and dir', async () => {
    const user = userEvent.setup()
    render(<App />)
    const expected = [
      ['العربية', 'ar', 'rtl', ar.title],
      ['עברית', 'he', 'rtl', he.title],
      ['English', 'en', 'ltr', en.title],
    ]
    for (const [button, lang, dir, title] of expected) {
      await user.click(screen.getByRole('button', { name: button }))
      expect(document.documentElement.lang).toBe(lang)
      expect(document.documentElement.dir).toBe(dir)
      expect(screen.getByRole('heading', { level: 1 }).textContent).toBe(title)
    }
  })
})

describe('evidence selection', () => {
  it('shows only the sources of the selected statement, by keyboard too', async () => {
    const user = await renderInEnglish()
    expect(evidence().getByText('Seg-002')).toBeTruthy()

    const observation = screen.getByRole('button', { name: /No swelling seen/ })
    observation.focus()
    await user.keyboard('{Enter}')

    expect(observation.getAttribute('aria-pressed')).toBe('true')
    expect(evidence().getByText('Seg-005')).toBeTruthy()
    expect(evidence().queryByText('Seg-002')).toBeNull()
  })
})

describe('approval', () => {
  it('stays disabled until the suggestion has a decision', async () => {
    const user = await renderInEnglish()
    expect(approveButton().disabled).toBe(true)

    await user.click(screen.getByRole('button', { name: en.review }))
    expect(evidence().getByText(en.noEvidence)).toBeTruthy()
    await user.click(screen.getByRole('button', { name: en.accept }))

    expect(approveButton().disabled).toBe(false)
    await user.click(approveButton())
    expect(screen.getByText(en.demoApproved)).toBeTruthy()
  })

  it('editing another statement does not unlock approval', async () => {
    const user = await renderInEnglish()
    await user.click(screen.getByRole('button', { name: en.edit }))
    const box = screen.getByRole('textbox', { name: en.editLabel })
    await user.clear(box)
    await user.type(box, 'Right knee pain.')
    await user.click(screen.getByRole('button', { name: en.save }))

    expect(screen.getByText(en.statusEdited)).toBeTruthy()
    expect(approveButton().disabled).toBe(true)
  })
})
