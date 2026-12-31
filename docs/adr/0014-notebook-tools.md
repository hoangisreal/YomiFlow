# ADR-0014: Notebook tools: replacement rules, term sets, style presets, model probe

**Status:** accepted (amended 2026-12-31)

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
- **Merge or split identities:** preview the resulting notebook at its current revision. A merge
  keeps the chosen target, records the former codes so dialogue still resolves, and puts colliding
  address rules into proposals (settled rules take priority over guesses). Self-relations are shown before removal. Splitting an alias creates
  a separate person. Old dialogue codes stay with the original; references by alias follow the new person. Terms remain unchanged. The reader
  confirms the preview and can undo via the same revision-checked notebook replacement.
- **Notebook checks:** counts per term with the lines behind them, warnings for nested names. Term sets are CSV
  (`source,target,note`), to avoid a dependency, and an import only adds. Two more columns appear when needed: other
  names, and the mark of a phrase kept as it is.
- **One way to change the notebook:** a list of changes (add, edit or delete a person, a pair, a term; set the style
  note) applied to the notebook by one pure function, `apply_changes`, all of them or none. A change names only the
  fields it sets, so an edit made elsewhere to the others stays. Only the entries named are checked: a fault an old
  notebook has does not block the rest. What the reader writes is `confirmed`. A person goes with their pairs and
  narrated chapters; the app says how many first, and their code is never given to another, since the notes of
  translated lines name speakers by code. A pair edited in a later volume leaves the earlier ones alone, whichever
  way it is edited; a deletion cannot, so the app asks first.
- **A stale edit is refused**, never merged: each save carries the `revision` it was made from. Undo saves the
  notebook from before a deletion, with the revision right after it, so it cannot take back anything later. It is
  accepted with the faults that notebook had: the server kept it.
- **A shared notebook is a format of its own** (`yomiflow_notebook`, a version), not the stored JSON: names, forms of
  address, terms and the style note, without quotes, phrases kept as they are, style examples, suggestions, narrators
  by chapter or our own ids. The reader's notes and descriptions go along, and the app says so. One that comes in is a
  stranger's: sizes are limited, names and notes are put on one line since they enter prompts, and people are matched
  as reading ahead matches them (ADR-0003), one to one. It is compared entry by entry; blanks and new entries are
  ticked, what differs and the style note are not. A pair is one entry with all its stages, since a later one means
  something only after those before it. Two entries never write to the same place, so any choice of them can be saved,
  as ordinary changes to the notebook. `bible-import` without `--merge` still replaces the whole notebook, and nothing
  reads a shared one as that: `Bible` refuses it, and 0.6.2, which does not know the format, misses the `series` it
  asks for.
- **A model may propose changes, never make them.** Asked in the reader's words, the reduce model gets the request and
  the notebook (no quotes, no kept phrases, no text of the book) and answers with the same list of changes. They are
  checked like any other, sent back once when some cannot be used, and wait as an `event`, compared with the notebook
  as it is each time they are shown. The reader ticks what is saved, and any choice of the usable ones can be; a
  deletion is never ticked beforehand. A model cannot set a relation or where a pair starts, nor clear the words of a
  pair, since the rule table and the text decide those (ADR-0004). It is one paid call, and a second one when some
  cannot be used, under the volume lock and budget; what is usable of the first answer is kept when the second fails.
  The names of then are kept with it, so that an id given to somebody else does not pass for the person meant. A dry
  run never replaces a proposal that was paid for. The app sends the model its cost question named, and another one in
  Settings by then refuses the call. The command line saves a proposal unseen only onto the very notebook and volume
  number the model was shown, and later, without a new call, only the one whose id is given.
- **The free checks run again after an edit**, over the lines already translated, unless only a note, a
  description or the style changed; a failed check never makes a saved edit look refused. The app offers the paid
  retranslation of the scenes concerned and never starts it.
- **Find, replace and redo** pick lines by QA code or status. Job `segments` runs under the volume lock and budget.
- **Model probe:** one fixed sentence, with latency, tokens and cost. It is paid, so it asks first.
- **Suggestions from hand edits:** the edit is compared word by word with the machine text it replaced. A change seen
  in ≥ 2 lines becomes a suggested rule, or a notebook entry when one English phrase is behind it in ≥ 80% of its
  lines. A change of address is never a term. It is offline; dismissals are `event` rows.
- **Style examples:** the reader may supply source and target or select a hand-edited line.
  Save the examples with the revisioned series notebook; never change or unlock the selected line.
- **Style presets** fill the series' `style_notes`; they never change the system prompt.

## Not adopted
Chat as the main workflow; translating equal sentences once ("Yes." is `vâng`, `ừ` or `dạ` depending on the speaker);
game, image, audio and subtitle formats.
