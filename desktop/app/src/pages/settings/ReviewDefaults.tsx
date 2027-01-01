import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { Card, ErrorBox, Loading, Segmented } from '../../components/ui'
import { effortOf, reviewModel } from '../../lib/jobs/stages'
import { getReviewSettings, saveReviewSettings, type RefineMode, type ReviewDepth } from '../../lib/ui/features'

const MODES: RefineMode[] = ['session', 'both', 'editor']

export function ReviewDefaults() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [savedNotice, setSavedNotice] = useState(false)
  const query = useQuery({
    queryKey: ['review-settings'],
    queryFn: getReviewSettings,
  })
  const stages = useQuery({
    queryKey: ['stage-models'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/stage-models')),
  })
  const run = useQuery({
    queryKey: ['thinking'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/settings/thinking')),
  })
  const save = useMutation({
    mutationFn: saveReviewSettings,
    onSuccess: (next) => {
      qc.setQueryData(['review-settings'], next)
      setSavedNotice(true)
      window.setTimeout(() => setSavedNotice(false), 2500)
    },
  })
  if (query.isPending) return <Loading />
  if (query.isError) return <ErrorBox error={query.error} onRetry={() => void query.refetch()} />
  const data = save.isPending ? save.variables : query.data
  const level = stages.data && run.data && effortOf(stages.data, 'review', run.data.thinking)
  return (
    <Card title={t('review.settingsTitle')}>
      <div className="space-y-4 text-sm">
        <label className="flex items-start gap-3">
          <input
            type="checkbox"
            className="mt-0.5 size-4 accent-moss"
            checked={data.core_v2 ?? false}
            disabled={save.isPending || (!data.core_v2_available && !data.core_v2)}
            onChange={(e) => save.mutate({ ...data, core_v2: e.target.checked })}
          />
          <span>
            <span className="font-medium">{t('review.coreToggle')}</span>
            <span className="block text-xs text-ink-muted">
              {data.core_v2_available ? t('review.coreHint') : t('errors.core_v2_unavailable')}
            </span>
          </span>
        </label>
        <p className="text-ink-muted">{t('review.settingsHint')}</p>
        <fieldset className="space-y-2">
          <legend className="mb-2 font-medium">{t('review.refineMode')}</legend>
          {MODES.map((mode) => (
            <label key={mode} className="flex cursor-pointer items-start gap-3">
              <input
                type="radio"
                name="refine-mode"
                className="mt-0.5 size-4 shrink-0 accent-moss"
                checked={data.refine_mode === mode}
                onChange={() => save.mutate({ ...data, refine_mode: mode })}
              />
              <span>
                <span className="font-medium">{t(`review.refineModes.${mode}`)}</span>
                <span className="block text-xs text-ink-muted">{t(`review.refineHints.${mode}`)}</span>
              </span>
            </label>
          ))}
        </fieldset>
        <div className="space-y-1">
          <Segmented
            label={t('review.depth')}
            value={data.review_depth ?? 'sample'}
            onChange={(v) => save.mutate({ ...data, review_depth: v as ReviewDepth })}
            options={[
              { value: 'sample', label: t('review.depths.sample') },
              { value: 'whole', label: t('review.depths.whole') },
            ]}
          />
          <p className="text-xs text-ink-muted">{t('review.depthHint')}</p>
        </div>
        <label className="flex cursor-pointer items-start gap-3">
          <input
            type="checkbox"
            className="mt-0.5 size-4 accent-moss"
            checked={data.auto_review}
            onChange={(e) => save.mutate({ ...data, auto_review: e.target.checked })}
          />
          <span>
            <span className="font-medium">{t('review.autoReviewToggle')}</span>
            <span className="block text-xs text-ink-muted">{t('review.autoReviewHint')}</span>
          </span>
        </label>
        {stages.data && level && (
          <div className="space-y-1">
            <p className="text-ink-muted">
              {t('review.runsOn', {
                model: reviewModel(stages.data),
                level: t(`effort.levels.${level}`),
              })}
            </p>
            {reviewModel(stages.data) === stages.data.translate && <p className="text-amber">{t('review.sameModel')}</p>}
            {data.review_depth === 'whole' && (level === 'off' || level === 'low') && (
              <p className="text-ink-muted">{t('review.wholeEffort')}</p>
            )}
          </div>
        )}
        {savedNotice && <p className="text-xs text-moss">{t('review.saved')}</p>}
        {save.isError && <ErrorBox error={save.error} />}
      </div>
    </Card>
  )
}
