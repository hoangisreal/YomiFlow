// @vitest-environment happy-dom
import '@testing-library/jest-dom/vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { expect, test, vi } from 'vitest'
import { Menu } from './Menu'

test('scrolling closes the menu once its button moved, not a scroll from before it opened', () => {
  const from = document.createElement('button')
  let top = 300
  from.getBoundingClientRect = () => new DOMRect(0, top, 20, 20)
  const onClose = vi.fn()
  render(<Menu at={{ x: 0, y: 0, label: 'Actions', items: [{ label: 'Reset', onPick: vi.fn() }], from }} onClose={onClose} />)

  // The page had stopped here already; the browser tells about it one frame after the click.
  fireEvent.scroll(document)
  expect(onClose).not.toHaveBeenCalled()
  expect(screen.getByRole('menuitem', { name: 'Reset' })).toBeInTheDocument()

  top = 260
  fireEvent.scroll(document)
  expect(onClose).toHaveBeenCalledOnce()
})
