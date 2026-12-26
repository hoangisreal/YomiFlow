# Security policy

## Reporting a vulnerability
Please report privately; do not open a public issue for a security problem. Either:
- GitHub's **"Report a vulnerability"** button on the
  [Security tab](https://github.com/hoangisreal/YomiFlow/security/advisories/new) of the repository (private
  vulnerability reporting), or
- if that button is missing or you have no GitHub account, open a public issue titled only "Security contact
  request", with no details: the maintainer replies with a private channel (an advisory draft you are invited
  to, or an e-mail address) before you share anything.

Include the version, OS, steps to reproduce and the impact you expect; you will get an answer within 14 days.

Only the latest release is supported with security fixes.

## What is in scope
- The local API of the desktop sidecar and `yomiflow serve` (`127.0.0.1`, per-launch bearer token, Host and
  origin checks, upload size limits).
- The opt-in OPDS listener on the LAN (`web/opds.py`, ADR-0016): read-only, `out/` only, Basic auth with a
  per-start PIN and a lockout per address, no `/api/v1` on that port.
- Secret storage: OS keyring, the password vault (`secrets/vault.py`), log and error redaction of API keys.
- EPUB/TXT import and export: path traversal, zip bombs, XML entity expansion, script injection into the
  exported book.
- Subscription agents started by YomiFlow (`codex`, `agy` over ACP, `claude`): sandboxing of their file access.

## Out of scope
- Malware already running as your OS user (it can read your keyring session and the data directory).
- The behaviour or data handling of third-party AI providers you choose to send text to.
- Calibre and other external tools you install yourself.

## Design notes
Each control above is pinned by tests under `tests/` (e.g. `test_public_snapshot.py`,
`test_web.py`, `test_llm_cli.py`); a report that one of them can be bypassed is in scope.
