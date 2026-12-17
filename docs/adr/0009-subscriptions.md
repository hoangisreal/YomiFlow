# ADR-0009: Subscriptions only through the vendor's own, unmodified client

**Status:** accepted (2026-12-08; `claude-cli` and `agy -p` removed 2026-12-09)

## Context
Many users pay for a chat subscription rather than API credit. Vendors allow some programmatic use of their own
clients but forbid third-party apps from routing requests through consumer credentials, reading OAuth tokens, or
acting as a raw model proxy. Terms change; the app must stay on the safe side of all of them.

## Decision
- Only launch the vendor's own binary: `codex exec` (`llm/cli.py`, kept until Sign in with ChatGPT is verified),
  ACP agents such as `agy acp` (`llm/acp.py`), and Sign in with ChatGPT (`llm/siwc.py`, OAuth PKCE for local open
  source apps; Responses API with `stream: true, store: false`, no `temperature`/`max_output_tokens`), labelled
  experimental until verified with a real account. Since 2026-12-15 Sign in with ChatGPT is the `chatgpt`
  provider (kind `siwc`): the user signs in from Settings (`/api/v1/chatgpt/sign-in`; the sidecar opens the
  browser and listens on loopback) or with `yomiflow chatgpt login`; tokens stay in the secret store.
- Never read or copy tokens; strip `*_API_KEY|*_BASE_URL|*_AUTH_TOKEN` from the child environment; do not override
  the agent's system prompt or disable its tools; one account, runs only when the user starts them; parallelism caps
  per account; exhausted quota stops the run. Cost is recorded as $0 but tokens are logged.
- Claude is used only with an API key (Anthropic's usage policy forbids routing through consumer subscriptions).
- **ACP file-write guard:** a spike found an ACP agent writing outside the job folder without asking. (a) The whole
  task is in the prompt and the translation is read from the reply — no job files. (b) The client declares no
  fs/terminal capabilities, allows only tool kinds `read`/`edit`/`search`/`think`, and checks every path-like value in
  `locations`, `rawInput` (recursively) and diffs; anything outside the job folder (or unprovable) cancels the session,
  kills the agent's process group and raises `SandboxViolationError`. Permission requests outside the folder are
  always denied. Since agents report `tool_call` once already in progress, (a) is the main barrier. OS sandboxing is
  future work.
- Each connection shows a ✅ official / ⚠️ conditional badge and a "terms are set by the vendor" note.
