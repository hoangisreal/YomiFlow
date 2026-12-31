# ADR-0009: Subscriptions only through the vendor's own, unmodified client

**Status:** accepted (2026-12-08; `agy -p` removed 2026-12-09, Sign in with ChatGPT 2026-12-24; Claude Code back as an
opt-in 2026-12-24)

## Context
Many users pay for a chat plan, not API credit. Vendors allow some use of their own clients but forbid other apps from
routing requests through consumer logins, reading OAuth tokens or acting as a proxy. Terms change; stay on the safe
side of all of them.

## Decision
- For an explicitly confirmed caption (#265), only the selected raster is attached to a fresh
  agy Helium Low conversation after ACP advertises image support. No fallback or automatic export.
- Launch only the vendor's own binary: `codex app-server`, or `codex exec` for a Codex without it (`llm/cli.py`,
  `llm/codex_server.py`), and ACP agents such as `agy acp` (`llm/acp.py`).
- **No sign-in of our own.** Sign in with ChatGPT (OAuth in the app) was never verified with a real account and held
  tokens, which Codex does better itself. Settings that name `chatgpt` still load (`REMOVED_PROVIDERS`): a step on it
  says to use Codex, a spare model on it is left out. Tokens it saved are deleted at the next start.
- Never read or copy another client's tokens. Strip `*_API_KEY`, `*_BASE_URL` and `*_AUTH_TOKEN` from the child's
  environment. Do not override the agent's system prompt, and never give it other tools. Tools, skills and folder
  context a book never needs may be switched off with the vendor's own config keys (`CODEX_LEAN`); a key that a
  version does not know is left out.
- **One live agent per run:** the process stays open and each chapter part is one conversation in it. The vendors
  cache what a conversation holds, not a text sent again: five scenes on Codex read 86% of their input from the cache
  instead of 61%, with 4k instead of 30k uncached tokens; agy reads 78-90% of each later scene instead of nothing
  (2026-12-24). A request continues a conversation only when that one holds the same instructions, model and words
  (`llm/live.py`); otherwise it opens a new one with the whole history. An error ends the conversation, and with an
  ACP agent the process. Agents end with their provider. The file guard also watches an agent that waits between two
  requests: a violation kills it at once and stops the run at its next request.
- One account, started by the user, with a cap on parallel requests; no quota left stops the provider run. Checkpointed desktop jobs wait before resuming (ADR-0021). Cost is $0, tokens
  are logged.
- **Claude Code on a personal plan is an experiment, off by default** (`claude_plan`, `ProviderProfile.enabled`).
  Anthropic does not let other products route requests through consumer plans without approval, so the app says so
  before the user turns it on, and recommends an API key. It runs `claude -p` with documented flags only: no tools, MCP,
  plugins or saved sessions (`llm/claude_code.py`), its own system prompt kept, ours appended. Measured on a Pro plan
  with Haiku 5.5: the notebook is read from the cache from the second question on; about 3k tokens that Claude Code adds
  after each question are not, nor are the earlier turns of a chapter. If Anthropic objects, delete the preset.
- OpenCode Go is used with its own API key (`opencode-go`). Its CLI spends the same plan and keeps every request in the
  database that also holds the login, so the book's text could not be kept out of it.
- **ACP file guard:** an agent was seen writing outside its job folder without asking. So the whole task is in the
  prompt and the answer is read from the reply, with no job files: that is the main barrier. The client also declares
  no fs or terminal ability, allows only `read`/`edit`/`search`/`think`, and checks every path in a call. A path
  outside the folder kills the process group and raises `SandboxViolationError`. OS sandboxing is future work.
- Each connection shows an official or conditional badge and says that the vendor sets the terms.
