# ADR-0010: API keys live in the OS keyring or an encrypted vault, never in config

**Status:** accepted (2026-12-08, backend choice 2026-12-09)

## Decision
- Keys are resolved only by `llm/keys.resolve_key`: env → `api_key_cmd` → secret store → `.env` (never loaded into
  `os.environ`; warns unless `chmod 600`). Keys never appear in config, argv, logs or exception messages; they are
  sent only over HTTPS (plain http only to loopback); logs mask them as `***`.
- Secret store (`secrets/`): the OS keyring (`keyring`: Keychain / Credential Manager / Secret Service) → if
  unavailable the user chooses a vault (`secrets.vault`, Argon2id 64 MiB / 3 passes / 4 lanes + AES-256-GCM,
  versioned header as AAD, atomic writes, 0600, unlocked with a master password per session; a new vault needs at least 8 characters, typed twice) or
  session-only memory.
  Never plaintext, never a key derived from a machine ID, never a silent downgrade.
- Windows limits a credential to 2560 bytes, so long secrets (OAuth tokens) are stored as an encrypted blob with a
  random key in the keyring; the probe uses the real size.
- The backend choice and keyring probe result live in `<config>/secrets/backend.json` (0600, no secrets);
  `<config>` is `~/.config/yomiflow` on Linux and the OS config folder on Windows/macOS, unless an older
  `~/.config/yomiflow` already exists there (kept, never moved). Startup opens
  only the chosen store; nothing chosen → no store and no probe. First `setup` probes the keyring and selects it if it
  works, otherwise asks the user to pick vault or session. A chosen keyring that later fails is an error, never a
  switch. A vault without a password at startup stays empty with a warning.
- The API is write-only: `PUT /api/v1/connections/{id}/secret` writes only the profile's `api_key_env` name and
  returns `{name, configured, source, backend, last4}` (`last4` only for values ≥ 12 chars); the body has no length
  constraint so a 422 cannot echo the key. `DELETE` removes the stored copy; env/`.env`/`api_key_cmd` are the user's
  files and are only reported in `source`. Vault `unlock`/`lock` are serialised; status codes: 404 unknown id, 409
  wrong state, 423 locked, 403 wrong password, 429 unlock in progress, 503 store error.

## Consequences
Protects against a stolen disk, backups and other users — not against malware running as the same user. Unsigned
macOS builds may ask for Keychain access again after each update.
