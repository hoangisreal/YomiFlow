# ADR-0003: Phase 1 builds a reviewed series bible (map → reduce)

**Status:** accepted (amended 2026-12-30)

## Context
Vietnamese needs a pronoun pair for every speaker and listener, and names must stay the same across a series. A
scene-level translator cannot see enough of the book to decide either.

## Decision
- Phase 1: cast list → **map** per chapter (facts with quotes) → **reduce** with a stronger model → the user reviews
  and pins. Phase 2 only reads the bible.
- Checkpoints are keyed by prompt version and model. Reduce has its own version, so changing it never pays for a new
  map. A failed chapter is retried alone.
- Model claims are checked: a map interaction whose quote (≥ 16 characters) is not in the chapter is dropped. A reduce
  without characters is asked for once more, then ends as `notebook_unusable`; it is never stored.
- An address edge A→B is anchored (volume, chapter, segment) and may change mid-story. `self_term` and `other_term`
  are Vietnamese pronouns; names and honorifics go to `call_name`.
- Later volumes get the series' edges as established and can only propose changes. Approving confirms the proposed
  edges; `queue --auto-approve` does not, because nobody looked. Pinned edges can only be proposed against.
- The glossary holds proper names and setting terms. Approved entries are mandatory for Phase 2, proposed ones hints.
- A term matches by any of its names. Its Vietnamese changes only while proposed and only under the same name: another
  language's name for it is added and changes nothing, and takes in the unreviewed entry that had this name. No name
  belongs to two terms (added 2026-12-30, ADR-0018).
- What a translated volume calls a person or a term stays when a later volume is read, reviewed or not: automatic
  mode reviews nothing, and over five volumes 16 of 63 people were renamed and 9 terms reworded. When two readings
  disagree on a gender, a reviewed one wins, else the one from more lines (of other volumes only translated ones count). If the new one loses, it may be about a
  brother or sister with the same surname: its names, pairs and narration are left out. If it wins over
  translated lines, the words and unreviewed pairs of the old gender go, the names stay (added 2026-12-30).
- Two characters merge only when one's primary name is the other's name or alias. A shared alias alone means two
  people: a real run once merged a heroine into the narrator (2026-12-09). For the same reason a known character takes
  over no name that somebody else answers to, and a new code is never another's name (added 2026-12-29).
- Pairs without usable words are asked about once more. A model that does not manage loses them; when it could not be
  asked (budget, connection, key) Phase 1 ends with that error, and the next run asks only this (added 2026-12-29).
- The bible is one JSON per series plus hashed snapshots. A rerun replaces only that volume's `proposed` entries, in
  one transaction; a partial one keeps the narrators of the chapters it could not read.

## Consequences
Address quality depends on the review; ADR-0004 makes it a matter of picking relations, not words.
