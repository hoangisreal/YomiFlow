---
paths:
  - src/yomiflow/llm/**
  - src/yomiflow/secrets/**
---

# LLM providers, keys, secret storage

Rules
- API keys only via `resolve_key` (env → `api_key_cmd` → secret store → `.env`): never printed, logged, put in an
  exception, or accepted from config values or CLI arguments. Child processes get `scrubbed_env` / `child_env`.
- Subscriptions only by launching the vendor's own, unmodified binary, or Sign in with ChatGPT (experimental). Never
  read or forward their credentials; the whole task goes in the prompt, no job files; any tool call outside the job
  folder raises `SandboxViolationError` and stops the run.
- Callers branch on the error type (`llm/errors.py`), never on text: `AccountError` switches the route,
  `RequestRejectedError`/`RefusalError` go to a fallback of another family for that scene, `TransientError` is retried
  by the runner, `FatalProviderError` stops the run (also an address that is no OpenAI-compatible API),
  `CallsStoppedError` means Ctrl-C came first and nothing was sent. `http_error` words an HTTP failure without the vendor body.
- Providers, default models or terms: discuss in an issue first. No OpenRouter `:free` models.

Add a provider preset (OpenAI-compatible: no new adapter)
1. `PRESETS` in `llm/profiles.py`: name, base URL, key variable, `caps`, `family` (the refusal fallback must differ).
2. `CATALOG` in `llm/catalog.py`: label, group, links, terms note (a test wants every preset there).
3. Optional logo: `desktop/app/src/lib/providerLogos.ts` + SVG in `desktop/app/src/assets/providers/`, credited in
   `THIRD_PARTY_NOTICES.md`; without one the app draws a letter.
4. Prices only when verified: `PRICES` in `llm/pricing.py`. A model without a price cannot be stopped by the budget.
5. `tests/llm/test_provider_catalog.py`, `desktop/app/src/lib/providerLogos.test.ts`.

Map (`src/yomiflow/`)
- `llm/base.py`: `Provider`, `make_provider` (profile kind → adapter), `model_family`
- `llm/profiles.py`: `ProviderProfile`, `ModelCaps`, `PRESETS`, `build_profiles`, `is_loopback`
- `llm/runtime.py`: `LLMRunner` (`complete`: budget, `_fit_caps`, retries, usage record; `stop_calls`), `RetryPolicy`
- `llm/openai_compat.py`: `OpenAICompatProvider`, `_mapped_errors`, `_cache_tokens`
- `llm/gemini.py`: `GeminiProvider`
- `llm/anthropic.py`: `AnthropicNativeProvider`; only for a profile with `kind = "anthropic"` in `config.toml`. The
  preset of that name uses the OpenAI-compatible endpoint, without prompt cache
- `llm/cli.py`: `CLIProvider` (`codex exec`)
- `llm/acp.py`: `ACPProvider`, `outside_paths` (ACP agents such as agy)
- `llm/siwc.py`: `SiwcProvider`, `SiwcSession`, `sign_in`
- `llm/pricing.py`: `price_for`, `cost_usd`, `Budget`, `is_deepseek_offpeak`
- `llm/keys.py`: `resolve_key`, `redact`, `install_log_redaction`, `scrubbed_env`
- `llm/connections.py`: `list_connections`, `local_server_down` (status without network)
- `llm/jsonout.py`: `ask_json` (validate with pydantic and an optional `check`, one retry)
- `llm/mock.py`: `MockProvider` (tests), `EchoProvider` (`--dry-run`)
- `llm/batch.py`: `BatchRunner`, a finished Batch API client that nothing calls yet
- `secrets/backend.py`: `setup`, `open_saved`, `DeferredStore`
- `secrets/vault.py`: `Vault`
- `secrets/keyring_store.py`: `KeyringStore`, `probe`

Tests: `tests/llm/`, `tests/secrets/`; fakes in `tests/support/llm_fakes.py`, `tests/support/keyring.py`,
`tests/support/fake_acp_agent.py`, `tests/support/fake_siwc.py`.
