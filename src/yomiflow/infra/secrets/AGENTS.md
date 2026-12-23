# `secrets/` — where API keys and OAuth tokens are kept (ADR-0010)

## Rules
- A secret is never printed, logged or put in an exception. Reading keys goes through `resolve_key` (`llm/keys.py`).

## Files
- `backend.py`: `setup`, `open_saved`, `DeferredStore`, `load_state` (which backend is active, chosen once)
- `keyring_store.py`: `KeyringStore`, `probe` (OS keyring)
- `vault.py`: `Vault` (password-protected file for machines without a usable keyring)
- `store.py`: `SecretStore`, `SessionStore`, `SecretStoreError` (the interface)

Use case: `services/secret_store.py`. Tests: `tests/infra/secrets/`; fake keyring in `tests/support/keyring.py`.
