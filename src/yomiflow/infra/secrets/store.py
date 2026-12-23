"""The secret store interface and its backends (ADR-0010).

Every backend stores ``name -> secret`` strings. Which backend is active is the user's choice
(keyring when usable, else vault or session); nothing here falls back to another one silently.
"""

import threading
from typing import Protocol


class SecretStoreError(Exception):
    """The backend could not read or write a secret (locked keyring, unreadable blob...)."""


class SecretStore(Protocol):
    backend: str  # short label shown to the user ("keyring", "vault", "session")

    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> None: ...


def _check(name: str, value: str) -> None:
    if not name or not value:
        raise ValueError("tên và giá trị bí mật không được để trống")


class SessionStore:
    """RAM only: secrets live until the process exits. For machines with no usable keyring
    whose user declined a vault password."""

    backend = "session"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        with self._lock:
            return self._data.get(name)

    def set(self, name: str, value: str) -> None:
        _check(name, value)
        with self._lock:
            self._data[name] = value

    def delete(self, name: str) -> None:
        with self._lock:
            self._data.pop(name, None)
