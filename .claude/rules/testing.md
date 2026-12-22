---
paths:
  - tests/**
---

# Test conventions

- Tests are under mypy strict too (`[tool.mypy] files = ["src", "tests"]`): every test returns `-> None`,
  fixtures are typed (`pytest.CaptureFixture[str]`).
- Layout mirrors `src/yomiflow/` by domain (`formats/`, `segment/`, `store/`, `bible/`, `align/`, `llm/`,
  `secrets/`, `pipeline/`, `qa/`, `web/`, `cli/`, `contract/`), with only `tests/conftest.py` and `tests/test_smoke.py`
  at the root. Shared helpers live in `tests/support/` (`epub_builder.py`, `ref_builder.py`, `yf_helpers.py`,
  `fake_*.py`, `paths.py`, `keyring.py`, `llm_fakes.py`, `pipeline.py`). Never import one test
  module from another; share doubles through `tests/support/`.
- Keep `tests/conftest.py` limited to universal hermetic guards (temp config/data dirs, secret-store reset,
  `awake.ENABLED = False`, default `_epubcheck` stub unless `@pytest.mark.epubcheck`).
- Registered pytest markers (`--strict-markers`): `calibre`, `epubcheck`, `slow`, `contract`. Run fast suites
  with `uv run pytest -m "not slow and not calibre"`.
- Patterns from `tests/test_smoke.py`: `@pytest.mark.parametrize` for lists, `capsys.readouterr().out` for CLI
  output, `pytest.raises(SystemExit)` for `--version`.
- Call the CLI through `cli.main([...])` with explicit argv, not a subprocess.
- No network: LLMs always go through `MockProvider` or the fakes in `tests/support/`;
  never read real API-key environment variables.
- Sample EPUBs are built in code (`tests/support/epub_builder.py`, see `tests/fixtures/README.md`): Calibre-style span
  soup, italic classes, `epub:type="noteref"` footnotes, fonts without Vietnamese diacritics, ruby.
- Use `tmp_path` for temporary EPUB/SQLite files; never write into `tests/fixtures/` at runtime.
- Never commit copyrighted book text or character names; use invented names in examples.
