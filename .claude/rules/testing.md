---
paths:
  - tests/**
---

# Test conventions

- Run one area while you work (`uv run pytest -q tests/store`), everything before a pull request. Markers (strict):
  `calibre`, `epubcheck`, `slow`, `contract`; fast run: `uv run pytest -m "not slow and not calibre"`.
- mypy strict covers tests: every test returns `-> None`, fixtures are typed (`pytest.CaptureFixture[str]`).
- Folders mirror `src/yomiflow/` by area; `pipeline/` also holds `prescan/` and `translate/`, `formats/` also `epub/`,
  `contract/` the cross-layer gates (OpenAPI, error codes, versions, docs, public tree).
- Only `conftest.py` and `test_smoke.py` sit at the root. Never import one test module from another. Shared code:
  - `tests/support/epub_builder.py`: `build_epub`, `Chapter`, `build_font`, sample bodies (`CALIBRE_SOUP_BODY`,
    `FOOTNOTE_BODY`, `SCENE_BREAK_BODY`, `JA_BODY`)
  - `tests/support/yf_helpers.py`: `fixture_volume` (imported two-chapter book), `translator_responder` (answers every prompt)
  - `tests/support/pipeline.py`: `make_translator`, `run_mock_prescan`, `flagged_volume`
  - `tests/support/llm_fakes.py`: `FakeOpenAI`, `FakeGenai`
  - `tests/support/paths.py`: `REPO_ROOT`, `load_script`
- No network, no real key variables: models are `MockProvider` or a fake from `tests/support/`.
- `tests/conftest.py` holds only the hermetic guards (temp config and data dirs, secret store reset, no sleep
  inhibitor, epubcheck stub unless marked).
- Call the CLI through `cli.main([...])` and read `capsys`, not a subprocess.
- Write files under `tmp_path`, never into `tests/fixtures/`. Books are built in code with invented text and names.
- A new subpackage joins `SUBPACKAGES` in `tests/test_smoke.py`.
