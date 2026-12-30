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

type Jobs = { kind: string; status: string }[]

// Jobs that neither write lines nor check them: how they ended says nothing about the checks.
const NO_LINES = new Set(['prescan', 'compare', 'reference-learn', 'notebook-suggest'])

/**
 * The last job that writes lines did not end well, so the checks at its end may not have run
 * (newest first): an empty list then means "not looked at", not "nothing found".
 */
export function checksCut(jobs: Jobs): boolean {
  const last = jobs.find((j) => !NO_LINES.has(j.kind))
  return last !== undefined && last.status !== 'done'
}

/**
 * What the issue inbox says when it lists nothing. QA only checks translated lines, so an empty
 * list on an untranslated volume means "nothing checked yet", not "no issues" (trial report
 * 2026-12-18: "No issues left. Nice!" at 0/18 lines). Dry-run echoes are not translations.
 */
export function inboxEmpty(s: Counts & { jobs: Jobs }): 'nothing' | 'unchecked' | 'partial' | 'clean' {
  if (s.translated === 0) return 'nothing'
  if (checksCut(s.jobs)) return 'unchecked'
  return s.translated < s.segments ? 'partial' : 'clean'
}
