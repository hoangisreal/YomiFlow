/** Line counts of a volume summary (GET /api/v1/volumes/{id}). */
type Counts = { segments: number; translated: number; dry_run?: number }

/** Lines the run has been through: translated, or echoed by a --dry-run (English source). */
export function written(s: Counts): number {
  return s.translated + (s.dry_run ?? 0)
}

/**
 * What the "done" screen says: every line translated (`translated`), every line through but
 * some only echoed by a dry run (`dry`: still English, release audit 2026-12-15), or not done.
 */
export function doneKind(s: Counts): 'translated' | 'dry' | null {
  if (s.segments === 0 || written(s) < s.segments) return null
  return (s.dry_run ?? 0) > 0 ? 'dry' : 'translated'
}
