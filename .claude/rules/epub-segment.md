---
paths:
  - src/yomiflow/epub/**
  - src/yomiflow/segment/**
  - src/yomiflow/qa/**
---

# EPUB, segmentation and QA

- Edit the EPUB in place on the original DOM: keep CSS, illustrations, TOC and manifest; never rebuild the book
  from text.
- `segment` turns inline markup into placeholders; on write-back the validator must confirm every placeholder is
  present, in order, with none extra, otherwise raise a typed error.
- Set `xml:lang`/`lang` to `vi` and check fonts for missing Vietnamese diacritics in `epub/`.
- Changing what segmentation produces bumps `PIPELINE_VERSION` (`segment/structure.py`).
- `qa` only reports/flags; it never overwrites `human_locked` translations.
- Tests for these modules use synthetic EPUBs as described in `tests/fixtures/README.md`.
