"""Which secret backend is active, chosen once and remembered (ADR-0010).

``<dir>/backend.json`` (0600, no secrets) holds the user's choice and the last keyring probe.
Startup calls :func:`open_saved`: it opens only what was chosen, reusing the cached probe when
the keyring backend is the same one, so no test secret is written at every start. Nothing is
chosen on the user's behalf except by :func:`setup`, which picks the keyring only when its probe
passes; a failing keyring raises :class:`BackendChoiceNeeded` so the UI can offer vault or
session. A chosen keyring that later fails is an error, never a quiet switch to another store.
"""

import dataclasses
import json
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Literal, get_args

import keyring
import keyring.backend

from yomiflow.infra.secrets.keyring_store import (
    NO_SECURE_KEYRING,
    KeyringStore,
    ProbeResult,
    _name,
    insecure,
    probe,
    resolve,
    unusable,
)
from yomiflow.infra.secrets.store import SecretStore, SecretStoreError, SessionStore
from yomiflow.infra.secrets.vault import DEFAULT_PARAMS, KdfParams, Vault, VaultError, _atomic_write
from yomiflow.shared.errors import coded

logger = logging.getLogger(__name__)

Backend = Literal["keyring", "vault", "session"]
STATE_FILE = "backend.json"
VAULT_FILE = "secrets.vault"
BLOB_DIR = "blobs"


class BackendChoiceNeeded(SecretStoreError):
    """No usable OS keyring: the user must pick the vault (master password) or session only."""

    def __init__(self, result: ProbeResult) -> None:
        if insecure(result.backend):
            message = f"{NO_SECURE_KEYRING} ({result.backend})"
        else:
            message = (
                f"không dùng được kho khóa của hệ điều hành ({result.error or result.backend})"
            )
        super().__init__(message)
        self.probe = result


class VaultLocked(SecretStoreError):
    """The vault is the chosen backend and needs the master password for this session."""


@dataclasses.dataclass(frozen=True)
class BackendState:
    choice: Backend | None = None
    probe: ProbeResult | None = None


def load_state(root: Path) -> BackendState:
    try:
        raw = json.loads((root / STATE_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return BackendState()
    except (OSError, ValueError) as err:
        # Resetting would mean choosing again silently: report it instead.
        raise coded(
            SecretStoreError(f"không đọc được {root / STATE_FILE}: {err}"),
            "secret_state_unreadable",
            path=str(root / STATE_FILE),
            reason=str(err),
        ) from None
    try:
        choice = raw.get("choice")
        if choice is not None and choice not in get_args(Backend):
            raise ValueError(f"loại kho không hợp lệ: {choice!r}")
        found = raw.get("probe")
        return BackendState(choice, ProbeResult(**found) if found else None)
    except (AttributeError, TypeError, ValueError) as err:
        raise coded(
            SecretStoreError(f"{root / STATE_FILE} bị hỏng: {err}"),
            "secret_state_broken",
            path=str(root / STATE_FILE),
            reason=str(err),
        ) from None


def save_state(root: Path, state: BackendState) -> None:
    data = {
        "choice": state.choice,
        "probe": dataclasses.asdict(state.probe) if state.probe else None,
    }
    try:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        _atomic_write(root / STATE_FILE, json.dumps(data, indent=1).encode("utf-8"))
    except (OSError, VaultError) as err:
        raise coded(
            SecretStoreError(f"không ghi được {root / STATE_FILE}: {err}"),
            "secret_state_unwritable",
            path=str(root / STATE_FILE),
            reason=str(err),
        ) from None


def _keyring(
    root: Path, state: BackendState, kr: keyring.backend.KeyringBackend | None, *, fresh: bool
) -> KeyringStore:
    kr = resolve(kr or keyring.get_keyring())
    cached = state.probe
    if fresh or cached is None or not cached.ok or cached.backend != _name(kr):
        cached = probe(kr)
        save_state(root, BackendState(state.choice, cached))
    if not cached.ok:
        raise unusable(BackendChoiceNeeded(cached), cached)
    return KeyringStore(kr, cached.max_size, root / BLOB_DIR)


def _vault(root: Path, password: str | None, kdf: KdfParams, *, create: bool) -> Vault:
    if not password:
        raise coded(
            VaultLocked("kho mật khẩu cần mật khẩu chủ để mở trong phiên này"),
            "vault_needs_password",
        )
    path = root / VAULT_FILE
    try:
        if create and not path.exists():
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            return Vault.create(path, password, kdf)
        return Vault.unlock(path, password)
    except VaultError:
        raise  # keeps WrongPasswordError distinct: the UI asks again instead of failing
    except OSError as err:  # mkdir/mkstemp on a full disk or read-only dir
        raise SecretStoreError(str(err)) from None


class DeferredStore:
    """Opens the real store on first use, so a vault asks for its password only when a key is
    actually needed (``yomiflow list`` must not prompt). A failed open is remembered: parallel
    runners must not each prompt again after a wrong password."""

    def __init__(self, backend: str, opener: Callable[[], SecretStore]) -> None:
        self.backend = backend
        self._opener = opener
        self._store: SecretStore | None = None
        self._error: SecretStoreError | None = None
        self._lock = threading.Lock()

    def open(self) -> SecretStore:
        """Open now (e.g. before reading a value from the same stdin as the password)."""
        with self._lock:
            if self._store is None:
                if self._error is not None:
                    raise self._error
                try:
                    self._store = self._opener()
                except SecretStoreError as err:
                    self._error = err
                    raise
                except (EOFError, OSError) as err:
                    # Ctrl-D or no usable stdin at the prompt: remembered like a wrong password.
                    self._error = VaultLocked(f"không đọc được mật khẩu chủ ({type(err).__name__})")
                    raise self._error from None
            return self._store

    def get(self, name: str) -> str | None:
        return self.open().get(name)

    def set(self, name: str, value: str) -> None:
        self.open().set(name, value)

    def delete(self, name: str) -> None:
        self.open().delete(name)


def open_saved(
    root: Path,
    *,
    kr: keyring.backend.KeyringBackend | None = None,
    password: str | None = None,
    ask_password: Callable[[], str] | None = None,
) -> SecretStore | None:
    """The backend the user chose earlier, or None when nothing was chosen yet.

    A vault opens with ``password``; without one, ``ask_password`` defers the prompt to the
    first secret read (:class:`DeferredStore`), else :class:`VaultLocked` is raised.
    """
    state = load_state(root)
    if state.choice is None:
        return None
    if state.choice == "keyring":
        return _keyring(root, state, kr, fresh=False)
    if state.choice == "vault":
        if password is None and ask_password is not None:
            ask = ask_password
            return DeferredStore("vault", lambda: _vault(root, ask(), DEFAULT_PARAMS, create=False))
        return _vault(root, password, DEFAULT_PARAMS, create=False)
    return SessionStore()


def setup(
    root: Path,
    choice: Backend | None = None,
    *,
    kr: keyring.backend.KeyringBackend | None = None,
    password: str | None = None,
    kdf: KdfParams = DEFAULT_PARAMS,
) -> SecretStore:
    """Choose a backend: ``None`` = re-check the current choice, or on first use the OS
    keyring if its probe passes (else :class:`BackendChoiceNeeded`). Changing an existing
    choice takes an explicit ``choice``: secrets are not carried between backends."""
    state = load_state(root)
    if choice is None:
        choice = state.choice
    if choice == "vault" and not password:
        raise coded(ValueError("kho mật khẩu cần mật khẩu chủ"), "vault_needs_password")
    store: SecretStore
    if choice in (None, "keyring"):
        store = _keyring(root, BackendState(state.choice, state.probe), kr, fresh=True)
        choice = "keyring"
    elif choice == "vault":
        store = _vault(root, password, kdf, create=True)
    else:
        store = SessionStore()
    save_state(root, BackendState(choice, load_state(root).probe))
    logger.info("secret backend: %s", choice)
    return store
