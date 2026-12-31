# `qa/` — automatic checks on translated lines

## Rules
- QA reports, it never edits a translation. A `human_locked` line only gets the format and status checks.
- The same checks guard refine and AI review: `regressions` runs `check_segment` on draft and candidate and refuses
  an edit that adds a finding. Loosening a check also loosens that guard; say so in the pull request.
- A false positive is fixed by the narrowest exception (a word pair, a neighbour), with the sentence as a new test
  case; keep the true positives in the same parametrised test.
- Dismissals are stored by fingerprint (segment, code, message, text): changing a message text brings back every
  dismissed finding of that code. A finding about the volume is compared without its line counts ("3/10 đoạn").
- Volume-level findings are only recomputed by a full `run_qa` (no `segment_ids`).
- New code: emit an `Issue`, decide membership in `SWITCHABLE_CODES` and `REGRESSION_CODES`, label it in
  `locales/` (`flow.rules.codes` when switchable, else `inbox.codes`, both languages), and give its message a form
  there (`issueText`: in Vietnamese the stored text word for word). Confidence: `issue_group` in
  `services/quality.py`.

## Files
- `checks.py`: `run_qa` (loads the volume, runs everything, drops switched-off codes, stores findings),
  `SWITCHABLE_CODES`
- `line_checks.py`: `check_segment` (per line: untranslated, placeholder, leaked_note, override, stale, fallback,
  translator_note_long, echo, english, length, repeat, quotes, utterances, lost_text, deviation, pronoun, glossary),
  `unambiguous_notes`, `address_check` (including advisory role_swap), `called_words` (whom a line turns to by name), `_japanese_left` (replaces echo/english/length for `ja`),
  `regressions`, `spoken`, `who_to_whom` (whose line a note says it is)
- `pronouns.py`: `forbidden_pronouns`, `sentences` · `leftovers.py`: `english_leftovers`, `is_echo`, `keep_phrases`
- `volume_checks.py`: `volume_issues`, `pronoun_flips`, `unresolved_issues`, `refine_pushback`,
  `spoken_pairs` (the pair the translation uses on purpose instead of the notebook's)

| Finding | Where |
|---|---|
| `pronoun` | `forbidden_pronouns`: terms outside the active edge; exceptions in `KINSHIP_PREV`, `KINSHIP_NEXT`, `MINH_PREV`, `ANH_COMPOUND_PREV`, `ANH_COMPOUND_NEXT`, `FRIEND_PREV`, `FRIEND_NEXT`, `PLURAL_PREV`, `THIRD_PERSON_NEXT` |
| `english` / `echo` | `english_leftovers`, `is_echo`, `allowed_words`, `EN_STOPWORDS`, `EN_VI_AMBIGUOUS`; kept phrases: `keep_phrases` |
| `length` | `LENGTH_MIN`, `LENGTH_MAX`, `JA_LENGTH_MIN`, `JA_LENGTH_MAX` |
| `leaked_note` | `leaked_codes` in `lines.py`: a `⟦…⟧` code inside the text; also on locked lines |
| `lost_text` | `lost_text` in `lines.py`, also asked again while translating; hides `utterances` and `length` of its line |
| `deviation` | a `p=` mark the line really uses; a mark the line does not follow is a `pronoun` finding |
| `glossary` / `glossary_drift` | `active_glossary` / `volume_issues` |
| `pronoun_flip` | `pronoun_flips`, `ADDRESS_REGISTER` |
| `bible_suspect` | `spoken_pairs`, else `refine_pushback` or `volume_issues`: one per pair |
| `refine_unresolved` | `unresolved_issues` |
| `translator_note_dup` | `translator_note_dupes` |

Tests: `tests/engines/qa/`. ADRs: 0007.
