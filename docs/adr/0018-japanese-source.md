# ADR-0018: Translate from the Japanese original

**Status:** accepted (amended 2026-12-31)

## Context
Many light novels have no English edition for years, and an English one has already flattened pronouns (俺/僕/私),
honorifics and furigana. Japanese EPUBs have no spaces, other quotes, ruby and vertical layout. The English pipeline
must not move: segmentation, prompts, caches and QA stay as they are.

## Decision
- **A language per volume**, `en` or `ja`, fixed at import: `dc:language` `ja*` with ≥ 2% kana, or ≥ 20% kana whatever
  the label. The user can override it; later only a re-import changes it. It is an `event`, so there is no migration.
- **Segmentation:** sentences end at 。！？, paragraphs split at 600 characters, 「…」 is speech, 『…』 is speech only as a
  whole paragraph, （…） is thought. Ruby reaches the model as `｜base《reading》` and becomes plain Vietnamese text, so
  no reading leaks into the export.
- **Prompts** are separate constants with `-ja-v*` versions, picked by `version_for`, so caches never mix. A test pins
  the hash of the English ones. The Japanese reduce prompt is derived from the English and raises if that drifts.
- **Names** are in Hepburn without macrons, family name first, as English editions write them, so one notebook serves
  both. Honorifics stay (`-san`, `-senpai`); a bare title is translated. No Sino-Vietnamese readings unless the
  glossary says so.
- **Terms** of a series with volumes in both languages are one entry with several names (`GlossaryEntry.aliases`:
  "Student Council" and 生徒会). Reduce gets the terms filed under the other language as "Known terms" and may name one
  in `known`; code takes only a name from that list, adds the new name and keeps the Vietnamese. A word translated
  volumes use under the new name is never dropped for it: the two entries then stay apart. The section and its
  instruction are left out in a series of one language, so its requests stay the same byte for byte (added 2026-12-30).
- **Hints:** code counts self-pronouns and call forms in quoted lines and passes them to reduce, as with the
  honorific cues (ADR-0004). Terms in Japanese script match as substrings.
- **QA:** an echo error when half the letters are still Japanese, a `japanese` warning for leftovers, a VI/JA length
  ratio of 1.3–7.5. Length guards count a Japanese character as 3.2 English ones.
- **Export** turns the book horizontal and left to right, and swaps the marks of lines without letters (「……」).

## Consequences
The Japanese prompts and ratios are first estimates, not measured on real books; tuning them bumps only the `-ja-`
versions. Chinese and Korean would fit the same switch but are out of scope.
