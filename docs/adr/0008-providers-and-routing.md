# ADR-0008: First-party APIs by default, OpenAI-compatible profiles, model routes

**Status:** accepted

## Decision
- **Defaults:** Phase 2 and map on `deepseek-flash`, reduce/refine on `deepseek-v4-pro`, refusal fallback
  `gemini-3.8-flash`. Thinking off. `[run] offpeak_only` waits for DeepSeek's discount window.
- Every OpenAI-compatible API goes through `llm/openai_compat.py` with a `ProviderProfile` (`llm/profiles.py`,
  `[providers.<name>]` in `config.toml`). A model without a price warns, because the budget cap cannot stop it.
  No OpenRouter `:free` models. Every request sends `User-Agent: YomiFlow/<version>`; profiles may add static
  `headers` and a `session_header` (a hash of the conversation prefix, stable across replays, used by some gateways
  for routing and caching).
- **Catalog** (`llm/catalog.py`): presets grouped as first-party API / gateway / this machine / subscription, with a
  key link, suggested models and a terms note shown in the UI (for example: a gateway whose terms target coding
  agents, or one that keeps rights over prompts). The Anthropic preset over the OpenAI-compatible endpoint has no
  prompt cache; the native adapter (`llm/anthropic.py`, `kind = "anthropic"` in `config.toml`) has.
- **User-added providers** live in `app-settings.json` next to `config.toml` (written by the app, JSON, 0600). Only
  `providers`, `models`, `export` and four `[run]` keys (`APP_RUN_KEYS`) are accepted; command-running fields
  (`api_key_cmd`, `binary`, `args`, `cli`, `kind`, `api_key_env`) are refused. Their key is stored as
  `YOMIFLOW_CUSTOM_<NAME>_API_KEY` so a custom provider can never read another provider's key. They cannot shadow presets or `config.toml` providers. Merge order: preset ←
  `config.toml` ← `app-settings.json`. Deleting one or changing its host deletes its key. Settings cannot change
  while a job runs or a model is pinned by a CLI flag (409).
- **Model capabilities** `ModelCaps{temperature, max_output_tokens, json_mode, prompt_cache, reasoning}` come from the
  profile's `caps` plus per-model `model_caps`; `LLMRunner` drops parameters a model does not accept.
- **Connections** (`llm/connections.py`) are derived from profiles: `kind ∈ api_key|chatgpt_plan|acp_agent|local`, a
  ✅/⚠️ safety badge, and a status computed locally (key source, binary on PATH, token) without network calls.
- **Routes:** each step has a primary model plus an ordered fallback chain (`[models] translate = [...]`).
  (1) Refusal/content filter (400/422) → try models of another family in the chain, then `fallback`, for that scene
  only. (2) `AccountError` (401/402/403, exhausted plan, broken login) → switch to the next chain model for the rest
  of the job. Never switch on an ACP sandbox violation, 404 or the "primary refuses everything" breaker. (3) Manual
  `switch_route` takes effect at the next scene. Fallback output is recorded `origin=fallback` with the model; the
  shared job `Budget` caps both. Each switch emits a `route` event. `PUT /api/v1/volumes/{id}/route` works only while
  a translation job of that volume runs in this process (else 409).
- `fallback` alone is only for refusals: running out of money is never a reason to send text to another vendor —
  only a chain the user listed may switch automatically.
- **Outages:** a scene whose model is down after retries fails alone (resume retries it). A request that never
  reached the server is `ConnectionLostError`; three such scenes in a row raise `NetworkDownError` (code
  `network_down`) and the run pauses instead of failing the rest of the book. A timeout is not a lost network.
- **Local servers and plans:** Ollama/LM Studio are probed before a run (`ai_not_running`, no retry loop). A profile's
  `max_parallel` (1–4) caps concurrent requests per provider for the whole process and `timeout_s` sets the request
  timeout; by default local servers and `cli`/`acp`/`siwc` take one request at a time with 900 s, network APIs
  are not capped and wait 600 s.
- `yomiflow estimate` uses measured token ratios × current prices (±30% for Phase 2 on flash).
