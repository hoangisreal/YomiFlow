// A book cover: the EPUB's own image when it has one, otherwise
// a generated SVG cover in the series' colour. SVG fill attributes are not styles, so the CSP
// (style-src 'self') leaves them alone.
import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { COVER_TONES, toneIndex, useCoverUrl, useNear, wrapTitle } from '../lib/ui/cover'

type Size = 'thumb' | 'shelf' | 'hero'

const WIDTH: Record<Size, string> = {
  thumb: 'w-10',
  shelf: 'w-[104px] md:w-[120px]',
  hero: 'w-[164px] lg:w-[232px]',
}

const SHADOW: Record<Size, string> = {
  thumb: 'shadow-cover',
  shelf: 'shadow-cover',
  hero: 'shadow-cover-hero',
}

export function BookCover({
  volumeId,
  bookHash,
  seriesName,
  ordinal,
  size,
  hasCover = true,
  className = '',
}: {
  volumeId: number
  bookHash: string // the volume's `source_sha256`
  seriesName: string
  ordinal: number
  size: Size
  hasCover?: boolean
  className?: string
}) {
  const box = useRef<HTMLDivElement>(null)
  const near = useNear(box)
  const cover = useCoverUrl(volumeId, bookHash, size === 'hero' ? 'large' : 'small', hasCover && near)
  const [loaded, setLoaded] = useState<string | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const url = cover.data ?? null
  const showImage = url !== null && failed !== url
  const pending = hasCover && cover.isPending

  return (
    <div
      ref={box}
      className={`book-spine ${size === 'hero' ? 'book-spine-wide' : ''} cover-radius relative aspect-[2/3] shrink-0 overflow-hidden ${WIDTH[size]} ${SHADOW[size]} ${className}`}
    >
      {/* On a shelf covers come in dozens while it scrolls: each shimmer and fade there costs frames. */}
      {pending && <div className={size === 'hero' ? 'shimmer absolute inset-0' : 'absolute inset-0 bg-paper-sunk'} aria-hidden />}
      {!pending && !showImage && <GeneratedCover seriesName={seriesName} ordinal={ordinal} size={size} />}
      {showImage && (
        <img
          src={url}
          alt=""
          decoding="async"
          onLoad={() => setLoaded(url)}
          onError={() => setFailed(url)}
          className={`absolute inset-0 size-full object-cover ${size === 'hero' ? 'transition-opacity duration-250' : ''} ${loaded === url ? 'opacity-100' : 'opacity-0'}`}
        />
      )}
    </div>
  )
}

function GeneratedCover({ seriesName, ordinal, size }: { seriesName: string; ordinal: number; size: Size }) {
  const { t } = useTranslation()
  const [bg, circle] = COVER_TONES[toneIndex(seriesName)]
  const lines = size === 'thumb' ? [] : wrapTitle(seriesName, 12, 4)
  const lineHeight = 15
  const bottom = 158
  const top = bottom - 14 - lines.length * lineHeight
  return (
    <svg viewBox="0 0 120 180" className="absolute inset-0 size-full" aria-hidden preserveAspectRatio="xMidYMid slice">
      <rect width="120" height="180" fill={bg} />
      <circle cx="98" cy="34" r="46" fill={circle} />
      <rect x="18" y="20" width="22" height="2" fill="#FFFDF8" opacity="0.55" />
      {lines.map((line, i) => (
        <text
          key={i}
          x="16"
          y={top + (i + 1) * lineHeight}
          fill="#FFFDF8"
          fontFamily="Literata, Georgia, serif"
          fontWeight="600"
          fontSize="13"
        >
          {line}
        </text>
      ))}
      {size !== 'thumb' && (
        <text
          x="16"
          y={bottom + 8}
          fill="#FFFDF8"
          opacity="0.8"
          fontFamily="'Be Vietnam Pro', system-ui, sans-serif"
          fontSize="8.5"
          letterSpacing="1.2"
        >
          {t('cover.volume', { n: ordinal }).toUpperCase()}
        </text>
      )}
    </svg>
  )
}
