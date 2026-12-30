# ADR-0008: First-party APIs by default, OpenAI-compatible profiles, model routes

**Status:** accepted (amended 2026-12-30)

## Decision
- **Defaults:** `deepseek-flash` for Phase 2 and map, `deepseek-v4-pro` for reduce and refine, `gemini-3.8-flash` for
  refusals, thinking off. `offpeak_only` waits for DeepSeek's discount hours.
- Every OpenAI-compatible API is a `ProviderProfile` (`[providers.<name>]`). Presets live in `llm/catalog.py` with key
  link, models and a note on terms. The Anthropic preset uses a native adapter, because its compatible endpoint has no
  prompt cache; it sends each model only the thinking and sampling fields that model accepts. Pricing resolves
  automatically in order: `config.toml` overrides → prices advertised by the provider's `GET /models` cached in `price-cache.json` → built-in `PRICES` floor (exact, alias, or stripped `vendor/` suffix,
  never DeepSeek off-peak on a gateway). When a response reports `usage.cost` (e.g. OpenRouter), that exact USD is
  recorded and counted by `Budget`. A model still without an upfront price is never blocked and confirms once,
  deferring spending limits to the provider account. No OpenRouter `:free` models.
- **Budget under parallel calls:** each call reserves its worst case before it is sent. One that only lacks what calls
  on their way still hold waits for them; the run ends on the budget only when what is spent leaves no room.
- **Prompt cache:** a vendor that documents a way to keep a conversation on the server holding its cache gets one:
  a hash of its first two messages, as a header (`session_header`) or `prompt_cache_key`. Where a cache must be asked
  for (Anthropic; Claude and Qwen on OpenRouter, `cache_marks`), `cache_points` marks the system prompt, the chapter
  and the last ask.
- **Effort per step** (`[effort]`, #154): each step and each spare model has its own level, as reasoning helps
  correcting more than translating. Unset, translate, refine and review follow `[run] thinking`, reading ahead uses
  `off`, a spare model follows translate. The level sits on the runner, so a route switch, a refused scene and a
  rescued line keep the one of the model that answers. Spare levels are kept by `provider:model`: a removed or moved
  model never shifts them. Phase 1 checkpoints leave the level out: a book is not read again because a
  setting changed.
- **Four levels for every vendor:** `off`, `low`, `medium`, `high`. Vendors differ (agy stops at `xhigh`, Codex goes to
  `max` and beyond, DeepSeek has no `medium`), and a list per model would have to be learned again for each. `off` is
  `low` on a model that cannot stop; a level it lacks becomes the nearest **lower** one (`nearest_effort`), so nobody
  pays for more than they chose.
- **Gateway reasoning:** the OpenRouter preset sends its unified `reasoning` parameter from YomiFlow's thinking level.
  `off` sends `enabled: false` when `GET /models` marks reasoning optional, and counts as `low` when reasoning is
  mandatory (e.g. Gemini 3.8 Flash rejects disabling) or that metadata is not cached. Other levels are sent as the
  nearest lower advertised effort, or as they are without metadata. Reasoning metadata is cached with prices and
  never blocks a run.
- **Providers added in the app** live in `app-settings.json`. Fields that run commands or name a key variable are
  refused, and their key is `YOMIFLOW_CUSTOM_<NAME>_API_KEY`, so none can read another provider's key. They cannot
  shadow a preset or `config.toml`. Changing the host deletes the key.
- `ModelCaps` says what a model accepts; `LLMRunner` drops the rest. Connection status is worked out locally, with no
  network call.
- **Routes:** each step has a main model and an ordered chain.
  1. A refusal (400/422) tries another family of the chain, then `fallback`, for that scene only.
  2. An `AccountError` (401/402/403, no quota) moves to the next model of the chain for the rest of the job.
     Three scenes in a row answered without one requested line count as one when the model cannot translate a
     neutral test line either: a subscription agent can send a notice as its answer instead of an error. A model
     that still translates the test line only declined those scenes; the run goes on.
  3. `switch_route` by hand ("Switch model…" in the run monitor) applies at the next scene, until that step ends. The
     app keeps the spare models that are still ahead of the run.

  Fixing pronouns and translating lines again follow the translate route too. An editing pass has its one model: the
  session pass is only worth asking of the model whose cache holds the session (ADR-0006).

  Never switch on a sandbox violation, a 404, or a main model that refuses everything. All models share one `Budget`.
- `fallback` is for refusals only: running out of money is no reason to send text to another vendor, unless the user
  listed it in the chain.
- **Outages:** a scene fails alone after its retries. Three scenes in a row that never reached the server pause the
  run (`network_down`). A timeout is not a lost network.
- Local servers are probed first (`ai_not_running`). They, `cli` and `acp` take one request at a time with
  900 s; network APIs are not capped and wait 600 s (Gemini 300 s). `max_parallel` and `timeout_s` override this,
  from the next job on. All jobs of the program share the turns of a provider; `LLMRunner` waits for one, not the
  adapter, so that Stop ends the wait and a call that never left is not counted.
- `estimate` uses measured token ratios × current prices (±30% for Phase 2 on flash).
