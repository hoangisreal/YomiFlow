# ADR-0014: Notebook tools: replacement rules, term sets, style presets, model probe

**Status:** accepted (2026-12-11)

## Context
Fixing recurring wording by hand is slow, and each series has its own terms and style. These tools work in the core,
`/api/v1` and the CLI first; the app exposes them.

## Decision
- **Replacement rules after translation:** global or per series; plain or regex; case sensitivity; order; on/off.
  Applied to machine output on every write (translate, retranslate, pronoun fix, refine), global first, never to
  `human_locked`. The placeholder validator runs again; a rule that breaks it is skipped for that segment. "Apply to
  translated text" has a preview and keeps the machine origin.
- The model's own text is kept in `translation.raw_text`; caches, replayed history, refine and pronoun fix all use
  it, and rules are always recomputed from it. Otherwise a rule matching its own output would apply twice on rerun
  ("Kei" → "Keiichi" → "Keiichiichi"). Disabling a rule and applying again restores the raw text. Text is NFC before
  matching.
- **Stronger bible:** segment counts per term/name with a view of those segments; warnings for nested names (one entry
  is a whole-word part of another); shared term sets as CSV (`source,target,note`) in the data folder — importing
  only adds new entries. CSV instead of xlsx to avoid a dependency.
- **Find/replace and bulk redo over `/api/v1`:** filter segments by QA code/status; job `segments` retranslates the
  chosen ones under `volume_lock` + `volume_budget`, skipping locked segments.
- **Model probe:** translate one fixed sentence and report latency, tokens and cost; it is paid, so the UI/CLI asks
  first.
- **Suggestions from hand edits:** the machine text a hand edit replaced (newest valid machine attempt of the
  line, or of the same source in the series) is diffed word by word against the edit; a change repeated in ≥ 2
  lines becomes a suggested rule (regex `\b…\b`, case-sensitive, so "anh" never hits "nhanh") or, when one
  English n-gram in every example's source is translated that way (whole words) in ≥ 80 % of its lines, a
  notebook entry. A rule for an insertion ("Rin" → "chị Rin") skips text already written that way; a change of
  address ("anh" → "cậu") is never a notebook term. Offline, no model. Dismissals are `event` rows (series-wide,
  append-only), so no table is added.
- **Style-note presets:** a few genre templates plus the user's own (files in the data folder); applying fills the
  series' `style_notes` for further editing and never changes the system prompt.

## Not adopted
Chat as the main workflow; translating duplicate source sentences once (Vietnamese depends on the speaker: "Yes." =
`vâng`/`ừ`/`dạ`); game/image/audio/subtitle formats.
