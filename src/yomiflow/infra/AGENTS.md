# `infra/` — `llm/` (providers, prices, budget), `secrets/` (keys), `system/`

The database has its own guide, `store/`.

## Rules
- API keys only via `resolve_key` (env → `api_key_cmd` → secret store → `.env`): never printed, logged, put in an
  exception, or accepted from config values or CLI arguments. Child processes get `scrubbed_env` / `child_env`.
- Subscriptions only by launching the vendor's own, unmodified binary; the app has no sign-in of its own. Never
  read their credentials; a tool call outside the job folder raises `SandboxViolationError` and stops the run.
- Callers branch on the error type (`llm/errors.py`), never on text: `AccountError` switches the route,
  `RequestRejectedError`/`RefusalError` go to a fallback of another family, `TransientError` is retried,
  `FatalProviderError` stops the run. A stop is `Cancelled`, no `LLMError`.
- A vendor's error body can echo the key or the book: quote it only through `vendor_message`. A reply the app cannot
  use goes to `keep_bad_reply` (database), never to the log (ADR-0027).
- New preset (OpenAI-compatible; discuss it in an issue first): `PRESETS` (`llm/profiles.py`, `family` must differ from
  the fallback) → `CATALOG` (`llm/catalog.py`) → optional logo (`lib/ui/providerLogos.ts` +
  `THIRD_PARTY_NOTICES.md`) → `PRICES` only when verified → `tests/infra/llm/test_provider_catalog.py`.

## Files
- `llm/base.py`: `Provider`, `make_provider`, `model_family` · `llm/types.py`: `LLMRequest`, `LLMResult`, `Usage`,
  `cache_points`
- `llm/profiles.py`: `ProviderProfile`, `ModelCaps`, `ModelReasoning`, `PRESETS`, `build_profiles`, `is_loopback`
- `llm/effort.py`: `level_sent`, `openai_effort`, `openrouter_effort` (what a vendor gets for each effort level)
- `llm/runtime.py`: `LLMRunner` (budget, `_fit_caps`, retries, usage; `stop_calls`, `keep_bad_reply`), `RetryPolicy`,
  `CallRecord`, `call_place` (the chapter and scene the calls inside are for)
- `llm/vendor_text.py`: `vendor_message`, `mask` (the only way to quote an error body)
- `llm/openai_compat.py`: `OpenAICompatProvider`, `_mapped_errors`, `_failed_upstream`, `_cache_tokens`
- `llm/deepseek.py`: `DeepSeekProvider` · `llm/gemini.py`: `GeminiProvider`
- `llm/anthropic.py`: `AnthropicNativeProvider`, `thinking_fields` (what each Claude model accepts)
- `llm/claude_code.py`: `claude_argv`, `read_claude`, `find_tool` (a program that is not on PATH)
- `llm/cli.py`: `CLIProvider`, `CODEX_LEAN` (Codex; `codex exec` when there is no app-server)
- `llm/codex_server.py`: `CodexSessions`, `CodexServer` (one live `codex app-server`)
- `llm/acp.py`: `ACPProvider`, `_Agent`, `_Lane` (a live agent), `outside_paths` (agy and other agents)
- `llm/live.py`: `held` (which open conversation already has a request's history)
- `llm/pricing.py`: `price_for`, `cost_usd`, `Budget`, `is_deepseek_offpeak`
- `llm/price_cache.py`: `PRICE_CACHE_NAME`, `load_price_cache`, `cached_prices_for`, `load_reasoning_cache`, `cached_reasoning_for`, `save_provider_prices`
- `llm/keys.py`: `resolve_key`, `redact`, `install_log_redaction`, `scrubbed_env`
- `llm/catalog.py`: `CatalogEntry`, `entry_for` (Settings page)
- `llm/connections.py`: `list_connections`, `local_server_down` (status without network)
- `llm/jsonout.py`: `ask_json` (pydantic check, one retry) · `llm/errors.py`: `LLMError`, `http_error`, `call_of`
- `llm/mock.py`: `MockProvider` (tests), `EchoProvider` (`--dry-run`)
- `llm/batch.py`: `BatchRunner` (finished Batch API client that nothing calls yet)
- `secrets/backend.py`: `setup`, `open_saved`, `DeferredStore`, `load_state` (the active store, chosen once)
- `secrets/keyring_store.py`: `KeyringStore`, `probe` · `secrets/vault.py`: `Vault` (password-protected file)
- `secrets/store.py`: `SecretStore`, `SessionStore`, `SecretStoreError` (the interface)
- `system/awake.py`: `keep_awake` · `system/filelock.py`: `held` · `system/opener.py`: `open_link`, `open_folder`

Tests: `tests/infra/`; fakes in `tests/support/`. ADRs: 0008, 0009, 0010, 0027.
