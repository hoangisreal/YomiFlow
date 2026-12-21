"""In-memory and failing keyring backends shared across secret-store and CLI tests."""

from __future__ import annotations

import keyring.backend
import keyring.errors


class DictKeyring(keyring.backend.KeyringBackend):
    """In-memory KeyringBackend with optional per-secret length limit (simulating Windows cap)."""

    priority = 1

    def __init__(self, limit: int | None = None) -> None:
        super().__init__()  # type: ignore[no-untyped-call]
        self.store: dict[tuple[str, str], str] = {}
        self.limit = limit

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        # Windows Credential Manager caps a blob at 2560 bytes (UTF-16 -> 1280 chars).
        if self.limit is not None and len(password) > self.limit:
            raise keyring.errors.PasswordSetError("blob too large")
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.store.pop((service, username))


class BrokenKeyring(DictKeyring):
    """KeyringBackend whose writes fail as if the OS keyring is locked."""

    def set_password(self, service: str, username: str, password: str) -> None:
        raise keyring.errors.KeyringLocked("locked")
