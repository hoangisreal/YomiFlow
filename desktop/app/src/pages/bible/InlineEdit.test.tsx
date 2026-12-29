// @vitest-environment happy-dom
import '@testing-library/jest-dom/vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import i18n from '../../i18n'
import { InlineEdit } from './InlineEdit'

afterEach(cleanup)

async function saving(typedMeanwhile?: string) {
  await i18n.changeLanguage('en')
  let saved = () => {}
  const onSave = vi.fn(() => new Promise<void>((done) => (saved = done)))
  render(<InlineEdit value="Rin" label="Name" disabled={false} onSave={onSave} />)
  fireEvent.click(screen.getByRole('button', { name: 'Name' }))
  const field = screen.getByRole('textbox', { name: 'Name' })
  fireEvent.change(field, { target: { value: 'Linh' } })
  fireEvent.keyDown(field, { key: 'Enter' })
  if (typedMeanwhile) fireEvent.change(field, { target: { value: typedMeanwhile } })
  await act(async () => saved())
  expect(onSave).toHaveBeenCalledExactlyOnceWith('Linh')
}

it('closes once saved', async () => {
  await saving()
  expect(screen.queryByRole('textbox')).toBeNull()
})

it('keeps what was typed while the first words were being saved', async () => {
  await saving('Linh Lan')
  expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue('Linh Lan')
})
