// @vitest-environment happy-dom
import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import i18n from '../../i18n'
import type { ShelfOf, Volume } from '../../lib/library/shelves'
import { Dialogs } from './Dialogs'
import type { Arranging } from './useArrange'

beforeEach(async () => {
  await i18n.changeLanguage('en')
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.setAttribute('open', '')
  }
})
afterEach(cleanup)

it('saves a series name that was typed and not picked from the list', async () => {
  const vol = { id: 1, title: 'Book', ordinal: 1, series_id: 1, series_name: 'Old' } as Volume
  const edit = vi.fn(async () => true)
  render(
    <Dialogs
      open={{ kind: 'edit', vol }} shelves={[{ id: 1, name: 'Old', volumes: [vol] } as unknown as ShelfOf]}
      arranging={{ edit } as unknown as Arranging} onClose={() => {}} onDone={() => {}}
    />,
  )
  const series = screen.getByRole('combobox', { name: i18n.t('shelf.series') })
  fireEvent.focus(series)
  fireEvent.change(series, { target: { value: 'A new series' } })
  fireEvent.blur(series)
  fireEvent.click(screen.getByRole('button', { name: i18n.t('shelf.save') }))
  await waitFor(() => expect(edit).toHaveBeenCalledWith(vol, 'Book', 1, { id: null, name: 'A new series' }))
})
