// @vitest-environment happy-dom
import '@testing-library/jest-dom/vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import i18n from '../i18n'
import { CoverageNotice } from './CoverageNotice'

describe('CoverageNotice', () => {
  afterEach(() => {
    cleanup()
  })

  it('says nothing when the whole book was read', () => {
    const { container } = render(<CoverageNotice documents={[]} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('tells a missing chapter file from one with text left out', async () => {
    await i18n.changeLanguage('en')
    render(
      <CoverageNotice
        documents={[
          { doc: 'Text/c2.xhtml', missing: 0, total: 0 },
          { doc: 'Text/c3.xhtml', missing: 30, total: 100 },
        ]}
      />,
    )
    expect(screen.getByText(/c2\.xhtml: missing or unreadable/)).toBeInTheDocument()
    expect(screen.getByText(/c3\.xhtml: about 30%/)).toBeInTheDocument()
  })
})
