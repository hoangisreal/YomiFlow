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
  const { rerender } = render(<InlineEdit value="Rin" label="Name" disabled={false} onSave={onSave} />)
  fireEvent.click(screen.getByRole('button', { name: 'Name' }))
  const field = screen.getByRole('textbox', { name: 'Name' })
  fireEvent.change(field, { target: { value: 'Linh' } })
  fireEvent.keyDown(field, { key: 'Enter' })
  if (typedMeanwhile) fireEvent.change(field, { target: { value: typedMeanwhile } })
  await act(async () => saved())
  rerender(<InlineEdit value="Linh" label="Name" disabled={false} onSave={onSave} />)
  expect(onSave).toHaveBeenCalledExactlyOnceWith('Linh')
}

it('closes once saved', async () => {
  await saving()
  expect(screen.queryByRole('textbox')).toBeNull()
})

it('says what a name was changed to while it was being edited', async () => {
  await i18n.changeLanguage('en')
  const field = (value: string) => <InlineEdit value={value} label="Name" disabled={false} onSave={async () => {}} />
  const { rerender } = render(field('Rin'))
  fireEvent.click(screen.getByRole('button', { name: 'Name' }))
  expect(screen.queryByText(/meanwhile/)).toBeNull()
  rerender(field('Lan'))
  expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue('Rin')
  expect(screen.getByText('Changed to “Lan” meanwhile')).toBeVisible()
})

it('keeps what was typed while the first words were being saved', async () => {
  await saving('Linh Lan')
  expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue('Linh Lan')
  expect(screen.queryByText(/meanwhile/)).toBeNull() // the new name is the reader's own
})
