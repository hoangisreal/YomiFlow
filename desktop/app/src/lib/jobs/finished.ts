/** Line counts of a volume summary (GET /api/v1/volumes/{id}). */
type Counts = { segments: number; translated: number; dry_run?: number; left_out?: number }

/** Lines the run has been through: translated, or echoed by a --dry-run (English source). */
export function written(s: Counts): number {
  return s.translated + (s.dry_run ?? 0)
}

/**
 * What the "done" screen says: every line translated (`translated`), every line through but
 * some only echoed by a dry run (`dry`: still English, release audit 2026-12-15), all but a few
 * lines no model could translate (`missing`; the sidecar decides how few), or not done.
 */
export function doneKind(s: Counts): 'translated' | 'dry' | 'missing' | null {
  const missing = s.left_out ?? 0
  if (s.segments === 0 || written(s) + missing < s.segments) return null
  if ((s.dry_run ?? 0) > 0) return 'dry'
  return missing > 0 ? 'missing' : 'translated'
}

/**
 * What the issue inbox says when it lists nothing. QA only checks translated lines, so an empty
 * list on an untranslated volume means "nothing checked yet", not "no issues" (trial report
 * 2026-12-18: "No issues left. Nice!" at 0/18 lines). Dry-run echoes are not translations.
 */
export function inboxEmpty(s: Counts & { checks_cut?: boolean }): 'nothing' | 'unchecked' | 'partial' | 'clean' {
  if (s.translated === 0) return 'nothing'
  if (s.checks_cut) return 'unchecked'
  return s.translated < s.segments ? 'partial' : 'clean'
}
