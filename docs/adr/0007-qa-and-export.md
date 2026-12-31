# ADR-0007: QA only reports; hand edits are inviolable; exports are re-validated

**Status:** accepted (amended 2026-12-31)

## Decision
- **Hand edits (`human_locked`) are never overwritten**: a guard in the transaction, a SQL condition and a trigger.
  Locks spread to other volumes by `source_hash` only for sentences of 40 characters or more.
- **Undoing an "apply all" of review suggestions** (added 2026-12-27, ADR-0023) unlocks the lines it wrote and
  brings back the machine text and the series' earlier hand edit, through `take_back_hand_edit` alone: only while
  the line is that very edit (same text and lock time). A line another volume locked from it meanwhile stays.
- **The reader may take a volume back to untranslated** (added 2026-12-25): the whole series, volumes, chapters or the
  notebook, without calling a model. Hand edits stay by default. They go only when the reader ticks that box and
  confirms a second time with the number of lines, through `remove_hand_edits` alone. The database is copied to
  `<data>/backups/` first whenever hand edits or a notebook go. Cached answers of the lines go too, or the next run
  would write the old text back. What was spent still counts, and exported files, the history of each line and an
  added reference translation stay.
- **QA warns and changes nothing.** It is negative: only pronouns the active edge forbids are flagged, with filters
  for third persons and nouns (`anh ấy`, `cô giáo`, `bà con`); a dropped pronoun is fine.
- **Possible role reversal** is an advisory finding only, separate from wrong vocabulary. Require
  an aligned English active clause and its two explicit Vietnamese roles in reverse; never infer
  reversal just from word order or missing words. The benchmark uses the same exception check.
- **The source settles what the Vietnamese leaves open** (changed 2026-12-24): `mình`/`ta` counts only when the
  English has an *I*, `bạn` not when it has a *friend*, words inside ‘…’ belong to someone else, and speech without a
  speaker note takes the speaker of its line. "On purpose" (`|p=`) excuses only the words it names. On a library of
  7,200 lines and five models: 9 false `pronoun` warnings gone, 48 slips found that the mark had hidden, 605
  `deviation` notes gone from lines that follow the table.
- **People talked about or called by name** (added 2026-12-24): each sentence is judged by its own original.
  `cô`/`chị`/`bà` may stand for a *she*, `anh`/`ông` for a *he*, once per mention that no other word ("hắn", "cô ấy")
  takes, while the sentence says "I" and "you" in the table's words, and not as the first word where the original has
  them as an object only ("Just listen to him"). The words for someone else are fine in the sentence that calls them
  by name ("Oh, hey, Ren"), not where the name is only mentioned. Three real chapters: 14 false warnings became 6. Of
  1,900 lines given a wrong word on purpose the check found 90% before and after, and a library lost no finding.
- **`lost_text` is an error** (added 2026-12-24): speech or narration of the source with no counterpart, or a remark of
  the model instead of a translation. It is judged by the letters that are missing, not by counting quotes, and it is
  checked while translating too, so the line is asked again at once. 14 findings on the same library, all real: lines
  that dropped a quote kept at most 58% of the letters spoken, lines that joined two kept 69% or more, so the limit is
  62%. Japanese is searched for remarks only until somebody measures how short good Vietnamese is there.
- Other line checks: leftover English, length, placeholders, quotes, utterance count, and `echo`, an answer ≥ 80%
  similar to its source, which is an error. Volume checks: `glossary_drift` (an approved term used in < 50% of ≥ 3
  segments), `bible_suspect` (ADR-0004) and `pronoun_flip`.
- "Ignore" is stored by fingerprint (segment, code, message, translation), so a new translation shows it again.
- **Every export is reopened and checked:** `mimetype`, `container.xml`, OPF, well-formed pages, no `<tN>` left.
  `epubcheck` is optional.
- `stale` lines block an export over `/api/v1` (409) unless `allow_stale`; the CLI warns.
- **Bilingual export** (opt-in) stays an edit of the DOM: each translated body block gets a copy of its original
  before it (`yf-src`). Ids move to the copy, so every link has one target. Headings, captions, lists and notes stay
  Vietnamese only. It has its own identifier and file name, to sit beside the plain export.
- The Review Desk's layers (Source, Draft, Final) come from `translation_attempt`; there is no extra table.
