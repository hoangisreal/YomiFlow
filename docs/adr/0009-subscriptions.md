# ADR-0009: Subscriptions only through the vendor's own, unmodified client

**Status:** accepted (2026-12-08; `claude-cli` and `agy -p` removed 2026-12-09)

## Context
Many users pay for a chat plan, not API credit. Vendors allow some use of their own clients but forbid other apps from
routing requests through consumer logins, reading OAuth tokens or acting as a proxy. Terms change; stay on the safe
side of all of them.

## Decision
- Launch only the vendor's own binary: `codex exec` (`llm/cli.py`) and ACP agents such as `agy acp` (`llm/acp.py`).
  Sign in with ChatGPT (`llm/siwc.py`, OAuth PKCE for local open-source apps) is experimental until verified with a
  real account; its tokens stay in the secret store.
- Never read or copy another client's tokens. Strip `*_API_KEY`, `*_BASE_URL` and `*_AUTH_TOKEN` from the child's
  environment. Do not override the agent's system prompt or tools.
- One account, started by the user, with a cap on parallel requests; no quota left stops the run. Cost is $0, tokens
  are logged.
- Claude is used with an API key only: Anthropic's policy forbids routing through consumer plans.
- **ACP file guard:** an agent was seen writing outside its job folder without asking. So the whole task is in the
  prompt and the answer is read from the reply, with no job files: that is the main barrier. The client also declares
  no fs or terminal ability, allows only `read`/`edit`/`search`/`think`, and checks every path in a call. A path
  outside the folder kills the process group and raises `SandboxViolationError`. OS sandboxing is future work.
- Each connection shows an official or conditional badge and says that the vendor sets the terms.
