// A provider's logo (lib/ui/providerLogos.ts) or, without one, a letter mark in a stable tone.
import { logoFor } from '../lib/ui/providerLogos'

const TONES = ['bg-moss/15 text-moss', 'bg-amber-soft text-amber', 'bg-rust-soft text-rust', 'bg-paper-sunk text-ink']
const FRAME = 'inline-flex size-8 shrink-0 items-center justify-center rounded-lg'

export function ProviderIcon({ id, label }: { id: string; label: string }) {
  const svg = logoFor(id)
  if (svg)
    return (
      // Static files from the app bundle, checked (providerLogos.test.ts) to hold no style or script.
      <span aria-hidden="true" className={`${FRAME} bg-paper-sunk text-ink [&>svg]:size-[18px]`} dangerouslySetInnerHTML={{ __html: svg }} />
    )
  const tone = TONES[[...id].reduce((sum, ch) => sum + ch.charCodeAt(0), 0) % TONES.length]
  const letter = (label.match(/[A-Za-z0-9]/)?.[0] ?? '?').toUpperCase()
  return (
    <span aria-hidden="true" className={`${FRAME} text-sm font-semibold ${tone}`}>
      {letter}
    </span>
  )
}
