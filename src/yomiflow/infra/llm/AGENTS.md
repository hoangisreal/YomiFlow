# `llm/` — providers, retries, budget, API keys

## Rules
- API keys only via `resolve_key` (env → `api_key_cmd` → secret store → `.env`): never printed, logged, put in an
  exception, or accepted from config values or CLI arguments. Child processes get `scrubbed_env` / `child_env`.
- Subscriptions only by launching the vendor's own, unmodified binary, or Sign in with ChatGPT (experimental). Never
  read their credentials; a tool call outside the job folder raises `SandboxViolationError` and stops the run.
- Callers branch on the error type (`errors.py`), never on text: `AccountError` switches the route,
  `RequestRejectedError`/`RefusalError` go to a fallback of another family, `TransientError` is retried,
  `FatalProviderError` stops the run, `CallsStoppedError` means nothing was sent.
- Providers, default models or terms: discuss in an issue first. No OpenRouter `:free` models.
- New preset (OpenAI-compatible): `PRESETS` (`profiles.py`, `family` must differ from the fallback) → `CATALOG`
  (`catalog.py`) → optional logo (`lib/ui/providerLogos.ts` + `THIRD_PARTY_NOTICES.md`) → `PRICES` only when verified
  (no price = the budget cannot stop it) → `tests/infra/llm/test_provider_catalog.py`.

## Files
- `base.py`: `Provider`, `make_provider`, `model_family` · `types.py`: `LLMRequest`, `LLMResult`, `Usage`
- `profiles.py`: `ProviderProfile`, `ModelCaps`, `PRESETS`, `build_profiles`, `is_loopback`
- `runtime.py`: `LLMRunner` (budget, `_fit_caps`, retries, usage; `stop_calls`), `RetryPolicy`
- `openai_compat.py`: `OpenAICompatProvider`, `_mapped_errors`, `_cache_tokens`
- `deepseek.py`: `DeepSeekProvider` · `gemini.py`: `GeminiProvider`
- `anthropic.py`: `AnthropicNativeProvider` (only `kind = "anthropic"` in `config.toml`)
- `cli.py`: `CLIProvider` (`codex exec`) · `acp.py`: `ACPProvider`, `outside_paths` (agy and other ACP agents)
- `siwc.py`: `SiwcProvider`, `SiwcSession`, `sign_in`
- `pricing.py`: `price_for`, `cost_usd`, `Budget`, `is_deepseek_offpeak`
- `keys.py`: `resolve_key`, `redact`, `install_log_redaction`, `scrubbed_env`
- `catalog.py`: `CatalogEntry`, `entry_for` (Settings page)
- `connections.py`: `list_connections`, `local_server_down` (status without network)
- `jsonout.py`: `ask_json` (pydantic check, one retry) · `errors.py`: `LLMError` and its subclasses
- `mock.py`: `MockProvider` (tests), `EchoProvider` (`--dry-run`)
- `batch.py`: `BatchRunner` (finished Batch API client that nothing calls yet)

Tests: `tests/infra/llm/`; fakes in `tests/support/`. ADRs: 0008, 0009, 0010.
