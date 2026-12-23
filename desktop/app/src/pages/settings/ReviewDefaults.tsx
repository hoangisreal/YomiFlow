import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Card, ErrorBox, Loading, Segmented } from '../../components/ui'
import { getReviewSettings, saveReviewSettings, type RefineMode } from '../../lib/ui/features'

export function ReviewDefaults() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [savedNotice, setSavedNotice] = useState(false)
  const query = useQuery({
    queryKey: ['review-settings'],
    queryFn: getReviewSettings,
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
  const data = query.data
  return (
    <Card title={t('review.settingsTitle')}>
      <div className="space-y-4 text-sm">
        <p className="text-ink-muted">{t('review.settingsHint')}</p>
        <Segmented
          label={t('review.refineMode')}
          value={data.refine_mode}
          onChange={(v) => save.mutate({ ...data, refine_mode: v as RefineMode })}
          options={[
            { value: 'session', label: t('review.refineModes.session') },
            { value: 'editor', label: t('review.refineModes.editor') },
          ]}
        />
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
        {savedNotice && <p className="text-xs text-moss">{t('review.saved')}</p>}
        {save.isError && <ErrorBox error={save.error} />}
      </div>
    </Card>
  )
}
