# ADR-0019: Translator's notes are opt-in per series and exported as EPUB footnotes

**Status:** proposed (2026-12-18)

## Context
Readers of fan translations expect a few short translator's notes for puns, foods, honorifics and cultural
references that a Vietnamese reader cannot infer. Phase 2 only returned translations. Notes change the prompt, the
output and the cost a little, so a series that did not ask for them must see no change at all: not in the prompt
bytes (provider prefix caches, `translation_cache` keys), not in the scene checkpoints, not in the exported book.

## Decision
- **Toggle in the bible, off by default.** `Bible.translator_notes: bool` sits beside `address_style` and, like it,
  is left out of the JSON while it has its default. The digest of a bible that never turned notes on is the one it
  always had, so scene checkpoints (`scene_turn.snapshot_hash`) and frozen snapshots are unaffected. No migration:
  the bible JSON is where series-level options already live. Set with `PUT /volumes/{vid}/bible/translator-notes`
  (`revision`, 409 when stale), the notebook page, or `yomiflow translator-notes <volume> [on|off]`.
- **Prompt.** With notes on, `system_prompt()` adds one section after the output format: a note goes at the end of
  its line as `⟦n#tn|nội dung⟧`, at most one per line, only for what a Vietnamese reader cannot infer, very few per
  chapter, Vietnamese, ≤ 40 words. The `⟦…⟧` form is the reply format's existing side channel (utterance notes
  `⟦n#k|sp>to⟧`), so the line format `[n] text` is untouched. `PROMPT_VERSION` becomes `p2-v6`; with notes off the
  system prompt is byte for byte the `p2-v5` one (a test pins its hash), and `prompt_version(bible)` keeps `p2-v5`
  in the cache keys of such series, so their caches stay valid across the upgrade. The context hash in every cache
  key covers the system prompt, so on and off can never share an entry anyway.
- **Parsing never fails a line.** Every `⟦…⟧` was already cut from the text, so a note can never reach the book even
  when the option is off. `parse_output` reads `⟦n#tn|…⟧` anywhere in the reply (on its line or a line of its own),
  `⟦tn|…⟧` without an id for the line it sits on, strips `<tN>` tags from a note (the API refuses them), drops
  empty notes, notes over 600 characters, notes for ids the reply does not have, and an unclosed `⟦n#tn|…` (cut
  from the text). The engine keeps notes only for the lines it asked for, and none at all while the option is off.
- **Cap in code.** At most `TRANSLATOR_NOTES_PER_CHAPTER` = 5 notes per chapter, counting notes already stored on
  the chapter's other lines (a line that failed this run keeps its stored note, so it counts). Over the cap the
  earliest lines keep theirs and later ones are dropped: a term is best explained where the reader first meets it.
  The prompt asks for fewer (usually none).
- **Storage.** The note is stored in `translation.notes` as one more `⟦n#tn|…⟧` token beside the utterance notes,
  and the translation cache keeps it with the line. Utterance-note parsing ignores it, reimport renumbers it with
  the others, replayed scene turns show it. `repo.set_translation_notes` changes only the notes, so a note edited
  or deleted by hand (`PUT`/`DELETE /segments/{sid}/note`, the editor) does not lock the line, and it is left out
  of the refine/review checkpoint hash, so editing it does not pay for a second refine. Notes come from the
  translation pass only: pronoun fix, redo, self-review and refine keep the stored note as it is (`_merge_notes`).
- **Hand edits.** Machine writes never touch a `human_locked` row (ADR-0007), so a note on a hand-edited line is
  kept through any later run. A note on an unlocked line is machine output like its text: retranslating that scene
  may replace or drop it.
- **Export.** With the option on, each noted block gets `<sup class="yf-noteref-sup"><a epub:type="noteref"
  href="#yf-tn-N" id="yf-tnref-N" class="yf-noteref">N</a></sup>` at its end, and the content document gets, at the
  end of its `<body>`, a `<div class="yf-tn-list">` of `<aside epub:type="footnote" id="yf-tn-N" class="yf-tn">`
  with a link back. Numbers run per document; ids already used by the book are skipped. A small stylesheet
  (`yomiflow-notes.css`) is added to the manifest and linked from those documents only. All of this is added to the
  original DOM next to the translated text (ADR-0001). EPUB 2 books, where `epub:type` and `<aside>` are not valid,
  get the same links and a `<div>`. With the option off, or with no notes, no writer runs and the book is byte for
  byte what it was. The export report counts `translator_notes`.
- **QA.** While the option is on: `translator_note_long` (over 40 words, machine lines only) and
  `translator_note_dup` (the same note, case and final punctuation aside, on a later line of the volume), both
  warnings, judged against the whole volume even when only some lines are rechecked. Not switchable per series:
  they only appear for series that asked for notes.

## Consequences
- Turning notes on changes only what is translated afterwards; already translated scenes keep their text and get
  notes only when retranslated. Turning them off leaves stored notes in place (the editor still shows them) but out
  of the export and QA.
- Cost: the section adds ~200 tokens to the cached system prompt and a few output tokens per note.

## Not adopted
- A migration with a `translator_note` table: the notes string already belongs to the line, follows it through
  cache, reimport and replay, and needs no new write path.
- Notes from refine or review: they would compete with the translation pass for the cap and could rewrite a note the
  reader already approved.

## History
- 2026-12-18: proposed.
