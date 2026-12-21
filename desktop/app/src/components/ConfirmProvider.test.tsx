// @vitest-environment happy-dom
import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { I18nextProvider } from 'react-i18next'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import { useConfirm } from '../lib/confirm'
import { ConfirmProvider } from './ConfirmProvider'

beforeAll(() => {
  if (!HTMLDialogElement.prototype.showModal) {
    HTMLDialogElement.prototype.showModal = function showModal() {
      this.setAttribute('open', '')
    }
  }
  if (!HTMLDialogElement.prototype.close) {
    HTMLDialogElement.prototype.close = function close() {
      this.removeAttribute('open')
    }
  }
})

function Harness({ save }: { save?: (usd: number) => Promise<void> }) {
  const confirm = useConfirm()
  const [result, setResult] = useState('idle')
  return (
    <div>
      <button
        type="button"
        onClick={() =>
          void confirm(
            'Proceed?',
            save ? { budget: { usd: 2, save } } : undefined,
          ).then((ok) => setResult(ok ? 'yes' : 'no'))
        }
      >
        Ask
      </button>
      <span data-testid="result">{result}</span>
    </div>
  )
}

describe('ConfirmProvider', () => {
  afterEach(() => {
    cleanup()
  })

  it('resolves true on confirm, false on cancel, and validates budget input', async () => {
    const save = vi.fn(async () => {})
    render(
      <I18nextProvider i18n={i18n}>
        <ConfirmProvider>
          <Harness save={save} />
        </ConfirmProvider>
      </I18nextProvider>,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    expect(screen.getByText('Proceed?')).toBeVisible()

    // Invalid budget keeps dialog open with an alert.
    const budgetInput = screen.getByRole('textbox', { name: i18n.t('budget.field') })
    fireEvent.change(budgetInput, { target: { value: 'abc' } })
    fireEvent.click(screen.getByRole('button', { name: i18n.t('common.confirm') }))
    expect(screen.getByRole('alert')).toHaveTextContent(i18n.t('budget.invalid'))
    expect(save).not.toHaveBeenCalled()

    // Valid budget saves and resolves true.
    fireEvent.change(budgetInput, { target: { value: '5' } })
    fireEvent.click(screen.getByRole('button', { name: i18n.t('common.confirm') }))
    await waitFor(() => expect(screen.getByTestId('result')).toHaveTextContent('yes'))
    expect(save).toHaveBeenCalledWith(5)

    // Cancel resolves false.
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    fireEvent.click(screen.getByRole('button', { name: i18n.t('common.cancel') }))
    await waitFor(() => expect(screen.getByTestId('result')).toHaveTextContent('no'))
  })
})
