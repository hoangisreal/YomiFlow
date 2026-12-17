---
paths:
  - tests/**
---

# Test conventions

- Tests are under mypy strict too (`[tool.mypy] files = ["src", "tests"]`): every test returns `-> None`,
  fixtures are typed (`pytest.CaptureFixture[str]`).
- Patterns from `tests/test_smoke.py`: `@pytest.mark.parametrize` for lists, `capsys.readouterr().out` for CLI
  output, `pytest.raises(SystemExit)` for `--version`.
- Call the CLI through `cli.main([...])` with explicit argv, not a subprocess.
- No network: LLMs always go through `MockProvider` or the fakes in `tests/fake_*.py`; never read real API-key
  environment variables.
- Sample EPUBs are built in code (`tests/epub_builder.py`, see `tests/fixtures/README.md`): Calibre-style span
  soup, italic classes, `epub:type="noteref"` footnotes, fonts without Vietnamese diacritics, ruby.
- Use `tmp_path` for temporary EPUB/SQLite files; never write into `tests/fixtures/` at runtime.
- Never commit copyrighted book text or character names; use invented names in examples.
