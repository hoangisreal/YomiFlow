# `bible/` — the series notebook ("Sổ tay") and forms of address

## Rules
- To change which words a pair gets, edit `xungho.toml` (first match wins, special cases first), not a prompt.
- Reviewed entries win: `confirmed`/`pinned` entries and `terms_from` `user`/`reference` are never overwritten by a
  run; a disagreement becomes a proposal. Load → merge → save is one `transaction`.
- `self_term`/`other_term` must pass `is_address_term`; names and honorifics belong in `call_name`.
- New optional `Bible` fields stay out of the JSON at their default (`canonical_json`): the digest keys scene turns.
- A use case that saves an edited bible calls `_note_changes` (`services/notebook.py`) in the same transaction: the
  event `bible.changed` keeps the offer to retranslate until `bible.redone`. Exception: `set_edge_words` taking the
  words the lines already use.

## Files
- `model.py`: `Bible` (`effective_edge`, `present_characters`, `digest`), `Character`, `Edge`, `GlossaryEntry`,
  `remap_volumes` (volumes that change number), `established_edges`, `bible_problems`, `changed_characters`, `former_narrators`; prompt rendering
  `render_characters`, `render_glossary`, `render_edges`, `split_noun_bank`
- `merge.py`: `merge_bibles` (one volume's reading into the series), `NamedLines`, `_same_person`
- `xungho.py`: `Relation`, `load_rules` (shipped table + the user's own file), `is_elder`, `known_gender`,
  `resolve`
- `terms.py`: `ADDRESS_WORDS`, `is_address_term`, `spelling_key` (compare Vietnamese terms by it, not by lower case alone)
- `match.py`: `TermMatcher` (many names in one pass)
- `changes.py`: `NotebookChange`, `reshape_person`, `apply_changes` (add, edit, delete one entry; every way in uses it),
  `from_volume_on`, `apply_to` (one change, in place)
- `share.py`: `share` (what is given away: no text of the book), `read_shared`, `compare` (a stranger's file, entry by entry)
- `proposal.py`: `proposed_entries` (what a model proposes, entry by entry)
- `usage.py`: `usage`, `lines_with`, `nested_names`
- `termsets.py`: `read_termset`, `merge_terms` (shared CSV term sets)
- `style_presets.py`: `BUILTIN`, `save_preset`
- `io.py`: `load_bible`, `save_bible`, `freeze`

Use cases: `services/address.py`, `services/notebook.py`. Tests: `tests/content/bible/`. ADRs: 0003, 0004, 0014, 0028.
