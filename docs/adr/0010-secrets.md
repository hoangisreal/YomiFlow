# ADR-0010: API keys live in the OS keyring or an encrypted vault, never in config

**Status:** accepted (2026-12-08, backend choice 2026-12-09, keyring without asking 2026-12-31)

## Decision
- Only `llm/keys.resolve_key` finds a key: environment → `api_key_cmd` → secret store → `.env` (never loaded into
  `os.environ`). Keys never appear in config, argv, logs or errors, and travel only over HTTPS or to loopback.
- The store is the OS keyring: the app sets it up when the first key is saved and says so beside the field, since a
  question about stores before the first key stopped readers who had no reason to choose. It can be changed at any time.
  Where there is no keyring, the key is not taken until the user picks a vault (`secrets.vault`: Argon2id, 64 MiB, 3
  passes, 4 lanes, AES-256-GCM; master password of 8 characters or more) or memory for the session. Never plain text,
  never a key derived from the machine, never a silent downgrade: a chosen keyring that fails later is an error.
- Windows limits a credential to 2,560 bytes, so long secrets are an encrypted blob with a random key in the keyring.
- The choice is in `<config>/secrets/backend.json` (no secrets). Startup opens only the chosen store and probes
  nothing before a choice.
- The API is write-only. `PUT /api/v1/connections/{id}/secret` returns `{name, configured, source, backend, last4}`,
  `last4` only for 12 characters or more. The body has no length rule, so a 422 cannot echo the key. `DELETE` removes
  the stored copy only; the user's environment and files are just named in `source`.

## Consequences
This protects against a stolen disk, backups and other users, not against malware running as the same user. Unsigned
macOS builds may ask for Keychain access again after an update.
