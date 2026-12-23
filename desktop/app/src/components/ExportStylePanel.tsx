// EPUB font & typography customization panel (ADR-0022), CSP-safe (no inline style attributes).
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useConfirm } from '../lib/ui/confirm'
import {
  deleteFont,
  listFonts,
  previewClasses,
  saveExportStyle,
  STYLE_PRESETS,
  styleEquals,
  uploadFont,
  type ExportStyle,
  type TextAlign,
} from '../lib/ui/features'
import { Button, ErrorBox, SELECT, StatusChip } from './ui'

interface Props {
  value: ExportStyle
  onChange: (next: ExportStyle) => void
}

export function ExportStylePanel({ value, onChange }: Props) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const fileRef = useRef<HTMLInputElement>(null)
  const [savedNotice, setSavedNotice] = useState(false)

  const fontsQuery = useQuery({
    queryKey: ['fonts'],
    queryFn: listFonts,
  })
  const fonts = fontsQuery.data ?? []
  const selectedFont = fonts.find((f) => f.id === value.font_preset)

  const upload = useMutation({
    mutationFn: uploadFont,
    onSuccess: (fam) => {
      void qc.invalidateQueries({ queryKey: ['fonts'] })
      onChange({ ...value, font_preset: fam.id })
    },
  })

  const remove = useMutation({
    mutationFn: async (fam: { id: string; name: string }) => {
      if (!(await confirm(t('exportStyle.deleteFontAsk', { name: fam.name })))) return false
      await deleteFont(fam.id)
      return true
    },
    onSuccess: (deleted) => {
      if (!deleted) return
      void qc.invalidateQueries({ queryKey: ['fonts'] })
      onChange({ ...value, font_preset: 'book' })
    },
  })

  const saveDefault = useMutation({
    mutationFn: saveExportStyle,
    onSuccess: (saved) => {
      qc.setQueryData(['export-style'], saved)
      setSavedNotice(true)
      window.setTimeout(() => setSavedNotice(false), 2500)
    },
  })

  const set = <K extends keyof ExportStyle>(key: K, val: ExportStyle[K]) => {
    setSavedNotice(false)
    onChange({ ...value, [key]: val })
  }

  return (
    <details className="rounded-xl border border-line bg-paper/50 p-3 text-sm">
      <summary className="cursor-pointer font-medium text-ink select-none">
        {t('exportStyle.toggle')}
      </summary>
      <div className="mt-3 space-y-4">
        <div className="flex flex-wrap gap-1.5">
          {(['book', 'novel', 'modern'] as const).map((preset) => (
            <Button
              key={preset}
              type="button"
              size="sm"
              variant={styleEquals(value, STYLE_PRESETS[preset]) ? 'primary' : 'ghost'}
              onClick={() => {
                setSavedNotice(false)
                onChange({ ...STYLE_PRESETS[preset] })
              }}
            >
              {t(`exportStyle.presets.${preset}`)}
            </Button>
          ))}
        </div>

        <div className="space-y-2">
          <label className="block">
            <span className="font-medium">{t('exportStyle.font')}</span>
            <div className="mt-1 flex flex-wrap items-center gap-2">
              <select
                value={value.font_preset}
                onChange={(e) => set('font_preset', e.target.value)}
                aria-label={t('exportStyle.font')}
                className={SELECT}
              >
                <option value="book">{t('exportStyle.bookFont')}</option>
                {fonts.map((f) => (
                  <option key={f.id} value={f.id}>
                    {f.name} ({f.faces.length})
                  </option>
                ))}
              </select>
              <input
                ref={fileRef}
                type="file"
                accept=".ttf,.otf,.woff,.woff2"
                className="hidden"
                onChange={(e) => {
                  const file = e.target.files?.[0]
                  if (file) upload.mutate(file)
                  e.target.value = ''
                }}
              />
              <Button
                type="button"
                size="sm"
                variant="ghost"
                pending={upload.isPending}
                onClick={() => fileRef.current?.click()}
              >
                {t('exportStyle.uploadFont')}
              </Button>
              {selectedFont?.source === 'custom' && (
                <Button
                  type="button"
                  size="sm"
                  variant="quietDanger"
                  disabled={remove.isPending}
                  onClick={() => remove.mutate({ id: selectedFont.id, name: selectedFont.name })}
                >
                  {t('exportStyle.deleteFont')}
                </Button>
              )}
            </div>
          </label>
          {selectedFont && (
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <StatusChip tone={selectedFont.vietnamese_ok ? 'done' : 'running'}>
                {selectedFont.vietnamese_ok
                  ? t('exportStyle.viOk')
                  : t('exportStyle.viMissing', { count: selectedFont.missing_vi?.length ?? 0 })}
              </StatusChip>
              {selectedFont.woff2_warning && (
                <span className="text-amber">{t('exportStyle.woff2Warning')}</span>
              )}
            </div>
          )}
          {fontsQuery.isError && <ErrorBox error={fontsQuery.error} />}
          {upload.isError && <ErrorBox error={upload.error} />}
          {remove.isError && <ErrorBox error={remove.error} />}
        </div>

        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <label className="block">
            <span className="text-xs text-ink-muted">{t('exportStyle.fontSize')}</span>
            <select
              value={value.font_size_pct ?? ''}
              onChange={(e) => set('font_size_pct', e.target.value ? Number(e.target.value) : null)}
              className={`mt-1 w-full ${SELECT}`}
            >
              <option value="">{t('exportStyle.default')}</option>
              {[90, 95, 100, 105, 110, 120, 130].map((n) => (
                <option key={n} value={n}>
                  {n}%
                </option>
              ))}
            </select>
          </label>

          <label className="block">
            <span className="text-xs text-ink-muted">{t('exportStyle.lineHeight')}</span>
            <select
              value={value.line_height ?? ''}
              onChange={(e) => set('line_height', e.target.value ? Number(e.target.value) : null)}
              className={`mt-1 w-full ${SELECT}`}
            >
              <option value="">{t('exportStyle.default')}</option>
              {[1.3, 1.4, 1.5, 1.55, 1.65, 1.85].map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
          </label>

          <label className="block">
            <span className="text-xs text-ink-muted">{t('exportStyle.align')}</span>
            <select
              value={value.text_align}
              onChange={(e) => set('text_align', e.target.value as TextAlign)}
              className={`mt-1 w-full ${SELECT}`}
            >
              <option value="default">{t('exportStyle.default')}</option>
              <option value="justify">{t('exportStyle.alignJustify')}</option>
              <option value="left">{t('exportStyle.alignLeft')}</option>
            </select>
          </label>

          <label className="block">
            <span className="text-xs text-ink-muted">{t('exportStyle.indent')}</span>
            <select
              value={value.text_indent_em ?? ''}
              onChange={(e) =>
                set('text_indent_em', e.target.value === '' ? null : Number(e.target.value))
              }
              className={`mt-1 w-full ${SELECT}`}
            >
              <option value="">{t('exportStyle.default')}</option>
              {[0, 1.2, 1.3, 1.5, 2].map((n) => (
                <option key={n} value={n}>
                  {n}em
                </option>
              ))}
            </select>
          </label>

          <label className="block">
            <span className="text-xs text-ink-muted">{t('exportStyle.paragraphGap')}</span>
            <select
              value={value.paragraph_gap_em ?? ''}
              onChange={(e) =>
                set('paragraph_gap_em', e.target.value === '' ? null : Number(e.target.value))
              }
              className={`mt-1 w-full ${SELECT}`}
            >
              <option value="">{t('exportStyle.default')}</option>
              {[0, 0.15, 0.35, 0.55, 0.9].map((n) => (
                <option key={n} value={n}>
                  {n}em
                </option>
              ))}
            </select>
          </label>

          <label className="block">
            <span className="text-xs text-ink-muted">{t('exportStyle.pageMargin')}</span>
            <select
              value={value.page_margin_pct ?? ''}
              onChange={(e) =>
                set('page_margin_pct', e.target.value === '' ? null : Number(e.target.value))
              }
              className={`mt-1 w-full ${SELECT}`}
            >
              <option value="">{t('exportStyle.default')}</option>
              {[0, 4, 8].map((n) => (
                <option key={n} value={n}>
                  {n}%
                </option>
              ))}
            </select>
          </label>
        </div>

        <div className="flex flex-wrap gap-x-6 gap-y-2 text-xs">
          <label className="flex cursor-pointer items-center gap-2">
            <input
              type="checkbox"
              className="size-4 accent-moss"
              checked={value.font_apply_headings}
              onChange={(e) => set('font_apply_headings', e.target.checked)}
            />
            <span>{t('exportStyle.applyHeadings')}</span>
          </label>
          <label className="flex cursor-pointer items-center gap-2">
            <input
              type="checkbox"
              className="size-4 accent-moss"
              checked={value.subset_fonts}
              onChange={(e) => set('subset_fonts', e.target.checked)}
            />
            <span>{t('exportStyle.subsetFonts')}</span>
          </label>
          <label className="flex cursor-pointer items-center gap-2">
            <input
              type="checkbox"
              className="size-4 accent-moss"
              checked={value.disable_hyphens}
              onChange={(e) => set('disable_hyphens', e.target.checked)}
            />
            <span>{t('exportStyle.disableHyphens')}</span>
          </label>
        </div>

        <div className="rounded-lg border border-line bg-paper-raised py-3">
          <p className="mb-1.5 px-3 text-[11px] uppercase tracking-wider text-ink-muted">
            {t('exportStyle.previewTitle')}
          </p>
          <div className={`space-y-0 text-sm text-ink ${previewClasses(value, fonts)}`}>
            <p>{t('exportStyle.previewLine1')}</p>
            <p>{t('exportStyle.previewLine2')}</p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            size="sm"
            variant="ghost"
            pending={saveDefault.isPending}
            onClick={() => saveDefault.mutate(value)}
          >
            {t('exportStyle.saveDefault')}
          </Button>
          {savedNotice && <span className="text-xs text-moss">{t('exportStyle.savedDefault')}</span>}
          {saveDefault.isError && <ErrorBox error={saveDefault.error} />}
        </div>
      </div>
    </details>
  )
}
