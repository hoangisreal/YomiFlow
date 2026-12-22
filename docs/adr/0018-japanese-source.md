# ADR-0018: Translate from the Japanese original

**Status:** proposed (2026-12-18)

## Context
YomiFlow was built for English EPUBs (ADR-0001, ADR-0005). Many light novels reach Vietnamese readers years
before an English edition exists, and an English edition is itself a translation: Japanese pronouns (俺/僕/私),
honorifics (-san, -senpai) and furigana are flattened into "I/you" before the Vietnamese pronoun choice
(ADR-0004) even starts. Japanese retail EPUBs also differ in form: no spaces, 「」/『』 quotes, 。！？ sentence ends,
`<ruby>` furigana, and vertical right-to-left layout.

The English pipeline must not move: its segmentation fingerprint, its prompts (and so every cache key and
checkpoint) and its QA stay as they are.

## Decision
**Source language per volume.** A volume is `en` (default) or `ja`. Import detects it: `dc:language` `ja*` with at
least 2% kana in the first ~50k characters, or 20% kana whatever the label says (a TXT converted to EPUB is
labelled `en`; a kanji-only Chinese book never reaches 2% kana). The user can override it on import or run
(`--source-lang auto|en|ja`, the API's `source_lang` form field, the app's import sheet) and on reimport. It is
stored as a `source.lang` event and read through a subquery in the volume select, so `VolumeRow.source_lang` needs
no migration; volumes without the event, all existing ones included, are `en`. Segmentation depends on it, so it
is fixed at import: changing it means `reimport --source-lang` (translations carry over as on any reimport).

**Segmentation (`segment/`).** For `ja`: sentences end at 。！？!? (and … before a closing quote), keeping
closing brackets attached; long paragraphs split at 600 characters (a kana or kanji is about one token, not a
quarter); 「…」 is speech, a whole-paragraph 『…』 is speech too (a voice over a device or in the head), 『…』 inside
narration is a title and stays narration, a whole-paragraph （…） is thought. Ruby is not a placeholder: the model
sees `｜base《reading》` (Aozora Bunko notation), only the base when the reading is emphasis dots or repeats the
base, and never `<rt>`/`<rp>` text as text to translate; on apply the whole `<ruby>` becomes Vietnamese text, so
the reading cannot leak into the export. English output is byte-identical (fingerprint test), but
`PIPELINE_VERSION` goes to 9 so a volume segmented by an older build is never matched with a Japanese-aware one
without the usual check. Effect on existing volumes: none for English (export re-segments, every segment still
matches, and the first export re-stamps the version, with one CLI note, as for v8: no re-segmentation,
translations, caches and checkpoints untouched); a Japanese book imported before this change is
`en` and keeps its English segmentation until reimported with `--source-lang ja`.

**Prompts.** English prompt constants are untouched (a test pins their SHA-256 to the previous release).
Japanese wording lives in separate constants with their own versions, so caches and checkpoints never mix:
`p1-ja-v1` (cast/map, written for Japanese on their own). Prompts that share text with the English ones (the
translate header, format rules and request wording; the reduce prompt, a variant of the English one) carry the
English version plus a Japanese revision: `p2-v5-ja-v1` (translate), `ref-v5-ja-v1`, `rev-v4-ja-v1`,
`redo-v1-ja-v1`, `red-v4-ja-v1`, so bumping the English version for a change in shared text also renews the
Japanese cache keys, and a Japanese-only change bumps only the `-ja-v*` part.
`version_for(version, lang)` picks the tag; the English path calls the same functions with `lang="en"` and gets
the same strings as before. The Japanese reduce prompt is the English one with a few phrases swapped and the
cue guide added (`_variant`), which raises at import if the English text ever drifts, so its rules are not
copied; the other Japanese prompts are written for Japanese text and kept as their own constants.

**Names.** Japanese names are written in Hepburn romanization without macrons (佐藤 → "Sato", 龍司 → "Ryuji"), in
the book's order (family name first), as English editions spell them, so a series that switches between English
and Japanese volumes keeps one notebook; the cast step is shown the series' known characters to reuse their names,
and a name the notebook already has wins. No Sino-Vietnamese readings unless the glossary says so. Honorifics after
a name stay as `-san`, `-kun`, `-chan`, `-sama`, `-senpai`, `-sensei`, `-dono` (the convention Vietnamese LN
readers know from English editions); a bare title is translated (お嬢様 → "tiểu thư").

**Prescan hints.** Code, not the model, counts self-pronouns (俺, 僕, 私, あたし, わたくし, 拙者…) and called forms
(name + さん/くん/ちゃん/先輩/様/先生/殿, bare 先輩/お兄ちゃん/お嬢様…) inside the 「」 of the lines the map cited for each
speaker → addressee, and gives reduce a "Japanese address cues" section. These are evidence like the English
honorific cues (ADR-0004): the Japanese call forms join the same `_CUES` table, so "佐藤先輩" moves a pair as
"Sato-senpai" does. Names and glossary terms in Japanese script are matched as substrings (Japanese has no word
boundaries); Latin terms keep whole-word matching.

**QA and length.** For `ja` the English-only checks (leftover English words, English echo, the VI/EN letter
ratio of 0.55–2.6) are replaced by: an echo error when half the letters are still kana/kanji; a `japanese` warning listing
kana/kanji runs or furigana marks left in the translation (switchable like `english`); a VI/JA length ratio of
1.3–7.5 characters for lines of 15+ characters, furigana readings removed. The translate-time length guards
count a Japanese character as 3.2 English ones, an estimate of how many Vietnamese characters it becomes (not yet
measured on real books).

**Export.** A Japanese book becomes horizontal left-to-right Vietnamese: `writing-mode` (and its `-epub-`,
`-webkit-` prefixes, `tb-rl`) becomes `horizontal-tb` in stylesheets, `<style>` and `style=""`; `word-break:
break-all` and `line-break: anywhere` (set for kana, ruinous for Latin words) become `normal`; the spine's
`page-progression-direction` becomes `ltr` and `primary-writing-mode` `horizontal-lr`. `text-combine-upright` is
left alone: it does nothing in horizontal text. `dc:language` becomes `vi`, and inner `xml:lang="ja"` marks go
as `en` marks did. A line with no letters (「……」, a silent reply) is no segment, so nothing translates
it: export swaps its marks for the Vietnamese ones (“…”, ?!).

## Consequences
- One more dimension in tests: a synthetic Japanese chapter (`tests/support/epub_builder.py: JA_BODY`) and vertical CSS
  cover detection, segmentation, prescan, QA and export; the English fingerprint and prompt hashes guard the rest.
- The Japanese prompts and ratios are first estimates, not measured on a benchmark of real books; tuning them
  only bumps the `-ja-` versions.
- Other source languages (Chinese, Korean) fit the same `source_lang` switch but are out of scope.
