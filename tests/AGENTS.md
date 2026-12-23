# `tests/` — pytest, mirrors `src/yomiflow/` by area

## Rules
- Run one area while you work (`uv run pytest -q tests/store`), everything before a pull request. Markers (strict):
  `calibre`, `epubcheck`, `slow`, `contract`; fast run: `uv run pytest -m "not slow and not calibre"`.
- mypy strict covers tests: every test returns `-> None`, fixtures are typed.
- `pipeline/` also holds `prescan/` and `translate/`, `formats/` also `epub/`, `contract/` the cross-layer gates
  (OpenAPI, error codes, versions, docs, public tree).
- Only `conftest.py` and `test_smoke.py` sit at the root. Never import one test module from another.
- No network, no real key variables: models are `MockProvider` or a fake from `support/`.
- `conftest.py` holds only the hermetic guards (temp dirs, secret store reset, no sleep inhibitor, epubcheck stub).
- Call the CLI through `cli.main([...])` and read `capsys`, not a subprocess.
- Write files under `tmp_path`, never into `fixtures/`. Books are built in code with invented text and names.
- A new subpackage joins `SUBPACKAGES` in `test_smoke.py`.

## Shared code
- `support/epub_builder.py`: `build_epub`, `Chapter`, `build_font`, `CALIBRE_SOUP_BODY`, `FOOTNOTE_BODY`,
  `SCENE_BREAK_BODY`, `JA_BODY`
- `support/yf_helpers.py`: `fixture_volume` (imported two-chapter book), `translator_responder`
- `support/pipeline.py`: `make_translator`, `run_mock_prescan`, `flagged_volume`
- `support/llm_fakes.py`: `FakeOpenAI`, `FakeGenai` · `support/fake_siwc.py`: `FakeSiwc`
- `support/fake_acp_agent.py`: `FakeAgent` · `support/keyring.py`: `DictKeyring`, `BrokenKeyring`
- `support/ref_builder.py`: `make_chapters` (book + translation pairs)
- `support/paths.py`: `REPO_ROOT`, `load_script`
