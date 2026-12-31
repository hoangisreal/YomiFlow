// Typed helpers for ADR-0022 (EPUB export styling & custom fonts) and ADR-0023 (autonomous AI review).
import { api, unwrap, unwrapVoid, upload, type Schemas } from '../../api/client'

export type TextAlign = Schemas['ExportStyle']['text_align']
export type RefineMode = Schemas['ReviewSettingsView']['refine_mode']
export type ReviewDepth = Schemas['ReviewSettingsView']['review_depth']
export type ExportStyle = Schemas['ExportStyle']
export type FontFaceInfo = Schemas['FontFaceInfo']
export type FontFamilyInfo = Schemas['FontFamilyInfo']
export type StyleReport = Schemas['StyleReport']
export type ReviewSettings = Schemas['ReviewSettingsView']
export type ConsistencyFinding = Schemas['ConsistencyFinding']
export type ChapterAuditScore = Schemas['ChapterAuditScore']
export type AuditReport = Schemas['AuditReport']
export type ReadResult = Schemas['ReadResult']
export type ReadFinding = Schemas['ReadFinding']
export type FindingKind = ReadFinding['kind']
export type ReviewActionLog = Schemas['ReviewActionLog']
export type ReviewReportView = Schemas['ReviewReportView']

export const NEUTRAL_STYLE: ExportStyle = {
  font_preset: 'book',
  font_apply_headings: false,
  subset_fonts: true,
  font_size_pct: null,
  line_height: null,
  text_align: 'default',
  text_indent_em: null,
  paragraph_gap_em: null,
  page_margin_pct: null,
  disable_hyphens: false,
}

export const STYLE_PRESETS: Record<'book' | 'novel' | 'modern', ExportStyle> = {
  book: NEUTRAL_STYLE,
  novel: {
    font_preset: 'liberation-serif',
    font_apply_headings: false,
    subset_fonts: true,
    font_size_pct: null,
    line_height: 1.5,
    text_align: 'justify',
    text_indent_em: 1.3,
    paragraph_gap_em: 0.15,
    page_margin_pct: null,
    disable_hyphens: true,
  },
  modern: {
    font_preset: 'open-sans',
    font_apply_headings: true,
    subset_fonts: true,
    font_size_pct: null,
    line_height: 1.55,
    text_align: 'left',
    text_indent_em: 0,
    paragraph_gap_em: 0.55,
    page_margin_pct: null,
    disable_hyphens: true,
  },
}

export const listFonts = async () => unwrap(await (await api()).GET('/api/v1/fonts'))

export const uploadFont = (file: File) => {
  const form = new FormData()
  form.append('file', file)
  return upload<FontFamilyInfo>('/api/v1/fonts', form)
}

export const deleteFont = async (fontId: string) =>
  unwrapVoid(await (await api()).DELETE('/api/v1/fonts/{font_id}', { params: { path: { font_id: fontId } } }))

export const getExportStyle = async () => unwrap(await (await api()).GET('/api/v1/settings/export-style'))

export const saveExportStyle = async (body: ExportStyle) =>
  unwrap(await (await api()).PUT('/api/v1/settings/export-style', { body }))

export const runStyledExport = async (
  vid: number,
  body: { allow_stale: boolean; title: string | null; bilingual: boolean; style: ExportStyle; captions?: Record<string, string> },
) => unwrap(await (await api()).POST('/api/v1/volumes/{vid}/export', { params: { path: { vid } }, body }))

export const getReviewSettings = async () => unwrap(await (await api()).GET('/api/v1/settings/review'))

export const saveReviewSettings = async (body: ReviewSettings) =>
  unwrap(await (await api()).PUT('/api/v1/settings/review', { body }))

export const getReviewReport = async (vid: number) =>
  unwrap(await (await api()).GET('/api/v1/volumes/{vid}/review-report', { params: { path: { vid } } }))

export const applySuggestion = async (vid: number, { segment_id, kind, line_hash = '', suggestion }: ReadFinding) =>
  unwrap(
    await (await api()).POST('/api/v1/volumes/{vid}/review-report/apply', {
      params: { path: { vid } },
      body: { segment_id, kind, line_hash, suggestion },
    }),
  )

export const applyAllSuggestions = async (vid: number, kinds: FindingKind[], ran_at: string) =>
  unwrap(
    await (await api()).POST('/api/v1/volumes/{vid}/review-report/apply-all', {
      params: { path: { vid } },
      body: { kinds, ran_at },
    }),
  )

export const undoApplyAll = async (vid: number, batch_id: string) =>
  unwrap(
    await (await api()).POST('/api/v1/volumes/{vid}/review-report/undo', {
      params: { path: { vid } },
      body: { batch_id },
    }),
  )

/** Leave a false alarm out of the report; `dismissed: false` brings it back. */
export const dismissFinding = async (
  vid: number,
  { segment_id, kind, line_hash = '' }: ReadFinding,
  dismissed = true,
) =>
  unwrapVoid(
    await (await api()).POST('/api/v1/volumes/{vid}/review-report/dismiss', {
      params: { path: { vid } },
      body: { segment_id, kind, line_hash, dismissed },
    }),
  )

export function styleEquals(a: ExportStyle, b: ExportStyle): boolean {
  return (
    a.font_preset === b.font_preset &&
    a.font_apply_headings === b.font_apply_headings &&
    a.subset_fonts === b.subset_fonts &&
    a.font_size_pct === b.font_size_pct &&
    a.line_height === b.line_height &&
    a.text_align === b.text_align &&
    a.text_indent_em === b.text_indent_em &&
    a.paragraph_gap_em === b.paragraph_gap_em &&
    a.page_margin_pct === b.page_margin_pct &&
    a.disable_hyphens === b.disable_hyphens
  )
}

/** Map ExportStyle choices onto discrete CSS utility classes (no inline style attributes). */
export function previewClasses(style: ExportStyle, fonts: FontFamilyInfo[]): string {
  const fam = fonts.find((f) => f.id === style.font_preset)
  const fontCls = fam?.category === 'sans' ? 'yf-prev-sans' : 'yf-prev-serif'

  const fs = style.font_size_pct
  const fsCls =
    fs == null
      ? 'yf-prev-fs-100'
      : fs <= 92
        ? 'yf-prev-fs-90'
        : fs >= 125
          ? 'yf-prev-fs-130'
          : fs >= 115
            ? 'yf-prev-fs-120'
            : fs >= 105
              ? 'yf-prev-fs-110'
              : 'yf-prev-fs-100'

  const lh = style.line_height
  const lhCls =
    lh == null
      ? 'yf-prev-lh-15'
      : lh <= 1.35
        ? 'yf-prev-lh-13'
        : lh >= 1.75
          ? 'yf-prev-lh-185'
          : lh >= 1.55
            ? 'yf-prev-lh-165'
            : 'yf-prev-lh-15'

  const alignCls =
    style.text_align === 'justify'
      ? 'yf-prev-align-justify'
      : style.text_align === 'left'
        ? 'yf-prev-align-left'
        : ''

  const indent = style.text_indent_em
  const indentCls =
    indent == null
      ? ''
      : indent <= 0.1
        ? 'yf-prev-indent-0'
        : indent >= 1.4
          ? 'yf-prev-indent-15'
          : 'yf-prev-indent-12'

  const gap = style.paragraph_gap_em
  const gapCls =
    gap == null
      ? ''
      : gap <= 0.05
        ? 'yf-prev-gap-0'
        : gap >= 0.75
          ? 'yf-prev-gap-9'
          : gap >= 0.4
            ? 'yf-prev-gap-55'
            : 'yf-prev-gap-2'

  const pad = style.page_margin_pct
  const padCls =
    pad == null || pad <= 1 ? 'yf-prev-pad-0' : pad >= 6 ? 'yf-prev-pad-8' : 'yf-prev-pad-4'

  return [fontCls, fsCls, lhCls, alignCls, indentCls, gapCls, padCls].filter(Boolean).join(' ')
}
