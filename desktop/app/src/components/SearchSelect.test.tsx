// @vitest-environment happy-dom
import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { SearchSelect } from './SearchSelect'

describe('SearchSelect', () => {
  afterEach(() => {
    cleanup()
  })

  it('filters options, selects via keyboard, and accepts custom typed values', () => {
    const onChange = vi.fn()
    render(
      <SearchSelect
        label="Model"
        value="deepseek:flash"
        options={['deepseek:flash', 'gemini:pro', 'anthropic:sonnet']}
        onChange={onChange}
        typedLabel={(typed) => `Use "${typed}"`}
        empty="No match"
      />,
    )

    const input = screen.getByRole('combobox', { name: 'Model' })
    fireEvent.focus(input)
    fireEvent.change(input, { target: { value: 'son' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(onChange).toHaveBeenCalledWith('anthropic:sonnet')

    onChange.mockClear()
    fireEvent.focus(input)
    fireEvent.change(input, { target: { value: 'custom:my-model' } })
    expect(screen.getByText('Use "custom:my-model"')).toBeInTheDocument()
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(onChange).toHaveBeenCalledWith('custom:my-model')
  })
})
