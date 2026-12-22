---
paths:
  - src/yomiflow/qa/**
  - tests/qa/**
---

# QA checks

Rules
- QA reports, it never edits a translation. A `human_locked` line only gets the format and status checks.
- The same checks guard refine and AI review: `regressions` runs `_check_segment` on draft and candidate and refuses
  an edit that adds a finding. Loosening a check also loosens that guard; say so in the pull request.
- A false positive is fixed by the narrowest exception (a word pair, a neighbour), with the sentence as a new test
  case; keep the true positives in the same parametrised test.
- Dismissals are stored by fingerprint (segment, code, message, text): changing a message text brings back every
  dismissed finding of that code.

Map
- `qa/checks.py`: `run_qa` (loads the volume, runs everything, drops codes switched off for the series, stores the
  findings); `_check_segment` (per line, in order: untranslated, placeholder, leaked_note, override, stale, fallback,
  translator_note_long, echo, english, length, repeat, quotes, utterances, deviation, pronoun, glossary);
  `_japanese_left` replaces echo/english/length for `ja`

| Finding | Where in `qa/checks.py` |
|---|---|
| `pronoun` | `forbidden_pronouns`: terms outside the active edge; exceptions in `KINSHIP_PREV`, `KINSHIP_NEXT`, `MINH_PREV`, `ANH_COMPOUND_PREV`, `ANH_COMPOUND_NEXT`, `FRIEND_PREV`, `FRIEND_NEXT`, `PLURAL_PREV`, `THIRD_PERSON_NEXT` |
| `english` / `echo` | `english_leftovers`, `is_echo`, `allowed_words`, `EN_STOPWORDS`, `EN_VI_AMBIGUOUS`; kept phrases: `keep_phrases` |
| `length` | `LENGTH_MIN`, `LENGTH_MAX`, `JA_LENGTH_MIN`, `JA_LENGTH_MAX` |
| `leaked_note` | `leaked_codes` in `translate/parse.py`: a `⟦…⟧` code inside the text; also on locked lines |
| `glossary` / `glossary_drift` | `active_glossary` / `_volume_issues` |
| `pronoun_flip` | `pronoun_flips`, `ADDRESS_REGISTER` |
| `bible_suspect` | `_volume_issues` and `refine_pushback` |
| `refine_unresolved` | `unresolved_issues` |
| `translator_note_dup` | `translator_note_dupes` |

Volume-level findings are only recomputed by a full `run_qa` (no `segment_ids`).

New code: emit an `Issue`, decide membership in `SWITCHABLE_CODES` and `REGRESSION_CODES`, label it in
`desktop/app/src/locales/` (`flow.rules.codes` when switchable, else `inbox.codes`, both languages), and give its
message a form there (`issueText`: in Vietnamese the stored text word for word). How sure a
finding is for the app: `issue_group` in `src/yomiflow/services/quality.py`.

Tests: `tests/qa/test_qa_checks.py`, `tests/qa/test_qa_pronoun.py`, `tests/qa/test_pronoun_flips.py`.
