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

/**
 * What the issue inbox says when it lists nothing. QA only checks translated lines, so an empty
 * list on an untranslated volume means "nothing checked yet", not "no issues" (trial report
 * 2026-12-18: "No issues left. Nice!" at 0/18 lines). Dry-run echoes are not translations.
 */
export function inboxEmpty(s: Counts): 'nothing' | 'partial' | 'clean' {
  if (s.translated === 0) return 'nothing'
  return s.translated < s.segments ? 'partial' : 'clean'
}
