import { describe, expect, it } from 'vitest'
import { NEUTRAL_STYLE, previewClasses, STYLE_PRESETS, styleEquals, type FontFamilyInfo } from './features'

const FONTS: FontFamilyInfo[] = [
  {
    id: 'liberation-serif',
    name: 'Liberation Serif',
    source: 'builtin',
    category: 'serif',
    faces: [],
    vietnamese_ok: true,
    missing_vi: [],
    woff2_warning: false,
  },
  {
    id: 'open-sans',
    name: 'Open Sans',
    source: 'builtin',
    category: 'sans',
    faces: [],
    vietnamese_ok: true,
    missing_vi: [],
    woff2_warning: false,
  },
]

describe('export style helpers', () => {
  it('maps presets onto discrete CSP-safe preview classes', () => {
    const novel = previewClasses(STYLE_PRESETS.novel, FONTS)
    expect(novel).toContain('yf-prev-serif')
    expect(novel).toContain('yf-prev-align-justify')
    expect(novel).toContain('yf-prev-indent-12')
    expect(novel).toContain('yf-prev-lh-15')

    const modern = previewClasses(STYLE_PRESETS.modern, FONTS)
    expect(modern).toContain('yf-prev-sans')
    expect(modern).toContain('yf-prev-align-left')
    expect(modern).toContain('yf-prev-indent-0')
    expect(modern).toContain('yf-prev-gap-55')
    expect(modern).toContain('yf-prev-lh-165')
  })

  it('compares styles field-by-field regardless of key order', () => {
    const reordered = {
      disable_hyphens: NEUTRAL_STYLE.disable_hyphens,
      page_margin_pct: NEUTRAL_STYLE.page_margin_pct,
      paragraph_gap_em: NEUTRAL_STYLE.paragraph_gap_em,
      text_indent_em: NEUTRAL_STYLE.text_indent_em,
      text_align: NEUTRAL_STYLE.text_align,
      line_height: NEUTRAL_STYLE.line_height,
      font_size_pct: NEUTRAL_STYLE.font_size_pct,
      subset_fonts: NEUTRAL_STYLE.subset_fonts,
      font_apply_headings: NEUTRAL_STYLE.font_apply_headings,
      font_preset: NEUTRAL_STYLE.font_preset,
    }
    expect(styleEquals(NEUTRAL_STYLE, reordered)).toBe(true)
    expect(styleEquals(NEUTRAL_STYLE, STYLE_PRESETS.novel)).toBe(false)
  })
})
