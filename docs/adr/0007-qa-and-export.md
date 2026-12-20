# ADR-0007: QA only reports; hand edits are inviolable; exports are re-validated

**Status:** accepted

## Decision
- **Hand edits (`human_locked`) are never overwritten** — enforced by a guard in the transaction, a SQL condition
  and a trigger. Automatic cross-volume locking by `source_hash` applies only to sentences ≥ 40 chars.
- **Negative QA:** only pronouns forbidden by the active edge are flagged (`tôi tao tớ ta mày ngươi cậu bạn tui mình
  anh em chị cô ông bà`), with third-person/noun filters (`anh ấy`, `cô giáo`, `bà con`, `tự mình`, group `mình`,
  `bạn` = friend…). Dropped pronouns are fine. QA only warns.
- Other checks: leftover English, length, placeholders, unbalanced quotes, utterance count; volume-level
  `glossary_drift` (an approved term matched < 50% over ≥ 3 segments), `bible_suspect` (one edge violated in ≥ 4
  segments, see ADR-0004) and `pronoun_flip` (a pair with no edge switches pronoun family between turns; max 3 per
  pair).
- `echo`: a translation ≥ 80% similar to its source (`difflib`, case-insensitive, source ≥ 20 chars) is an error
  "the AI did not translate"; not applied to hand edits.
- "Ignore" is stored by fingerprint (segment, code, message, translation): a changed translation shows the finding
  again.
- **Export validation:** the written `.epub` is always reopened to check `mimetype` (stored, first), `container.xml`,
  the OPF, that every spine document is well-formed XML, and that no `<tN>` leaked — independent of optional
  `epubcheck`.
- `stale` segments block export over `/api/v1` (409 with a count) unless `allow_stale`; the CLI exports with a
  warning. The export report includes `stale`.
- **Bilingual export** (opt-in, 2026-12-18): still an edit of the original DOM (ADR-0001). Each translated
  `p`/`div`/`blockquote` body block gets a deep copy of its English self, taken before the translation is
  applied, inserted right before it with class `yf-src`, `lang="en"` and a small grey style in an added
  `yomiflow-bilingual.css`. Ids move to the English copy so every link, footnote and TOC anchor points at one
  element. Headings, captions, list items/table cells, note blocks and paragraphs the TOC points to stay
  Vietnamese only; `dc:language` stays `vi`. It gets its own uuid5 identifier and is named
  `… (vi) (song ngữ).epub`, so it sits beside the plain export in a folder or a Calibre library.
- The Review Desk's three layers (Source / Draft = first valid machine translation / Final = current) are built
  from `translation_attempt`, no extra table.
