---
paths:
  - src/yomiflow/llm/**
  - src/yomiflow/prescan/**
  - src/yomiflow/bible/**
  - src/yomiflow/translate/**
  - bench/**
---

# LLM providers and prompts

- Default to first-party APIs (DeepSeek, Gemini SDK, native Anthropic in `llm/anthropic.py`, Batch API in
  `llm/batch.py`); other OpenAI-compatible endpoints go through a `ProviderProfile` (`llm/profiles.py`, presets in
  `llm/catalog.py`, user overrides in `config.toml`). No OpenRouter `:free` models.
- Subscriptions only by launching the vendor's own, unmodified binary: `codex exec` in `llm/cli.py`, ACP agents
  (`agy acp`) in `llm/acp.py`, Sign in with ChatGPT in `llm/siwc.py` (experimental). Strip `*_API_KEY` /
  `*_BASE_URL` from the child env, never read or forward their credentials, put the whole task in the prompt
  (no job files) and stop the run on any tool call outside the job folder.
- API keys only via `llm/keys.resolve_key` (env → `api_key_cmd` → `secrets/` store → `.env`): never printed,
  logged, put in exception messages, or accepted from config values or CLI arguments.
- Requests/responses go through pydantic models; model output is validated before it reaches `segment`/the DOM.
- The model only sees placeholder text from `src/yomiflow/segment/`, never raw XHTML.
- Tests use `MockProvider` (or the fakes in `tests/support/fake_*.py`); real API calls only in `bench/` or smoke runs,
  and only when a human asks for them.
- Phase 1 (`prescan`, `bible`) collects names and address rules for the whole series; Phase 2 (`translate`) only
  reads the bible and never edits it.
- Changing a prompt bumps its version constant (see `AGENTS.md`); providers, models or prompt strategy changes are
  discussed in an issue first. Benchmark output goes to `bench/out/` (gitignored); only aggregate tables are
  copied into `docs/BENCHMARK.md`.
