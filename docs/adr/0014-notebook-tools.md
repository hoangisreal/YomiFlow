# ADR-0014: Notebook tools: replacement rules, term sets, style presets, model probe

**Status:** accepted (2026-12-11)

## Context
Fixing recurring wording by hand is slow, and each series has its own terms and style. The tools live in the core,
`/api/v1` and the CLI; the app shows them.

## Decision
- **Replacement rules** (global, then per series; plain or regex) apply to machine output on every write, never to
  `human_locked`. A rule that breaks a placeholder is skipped for that line. Applying to translated text has a
  preview.
- **`translation.raw_text` keeps the model's own words.** Caches, replay, refine and pronoun fixes use it, and rules
  are always recomputed from it. Otherwise a rule could match its own output ("Kei" → "Keiichi" → "Keiichiichi").
  Turning a rule off and applying again restores the text.
- **Notebook checks:** counts per term with the lines behind them, warnings for nested names. Term sets are CSV
  (`source,target,note`), to avoid a dependency, and an import only adds.
- **Find, replace and redo** pick lines by QA code or status. Job `segments` runs under the volume lock and budget.
- **Model probe:** one fixed sentence, with latency, tokens and cost. It is paid, so it asks first.
- **Suggestions from hand edits:** the edit is compared word by word with the machine text it replaced. A change seen
  in ≥ 2 lines becomes a suggested rule, or a notebook entry when one English phrase is behind it in ≥ 80% of its
  lines. A change of address is never a term. It is offline; dismissals are `event` rows.
- **Style presets** fill the series' `style_notes`; they never change the system prompt.

## Not adopted
Chat as the main workflow; translating equal sentences once ("Yes." is `vâng`, `ừ` or `dạ` depending on the speaker);
game, image, audio and subtitle formats.
