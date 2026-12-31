"""The secret store: which backend holds the keys, setup, unlock and lock (ADR-0010)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from yomiflow.shared.errors import coded
from yomiflow.shared.paths import config_dir

if TYPE_CHECKING:
    from yomiflow.infra.secrets.store import SecretStore

logger = logging.getLogger(__name__)

# "Sign in with ChatGPT" (removed in 0.3.2) kept its tokens here.
OLD_SIGN_IN_FILE = "chatgpt-host.json"
OLD_SIGN_IN_SECRETS = ("SIWC_TOKENS", "SIWC_CLIENT")


def secrets_dir() -> Path:
    """Backend choice, vault file and keyring blobs: per user, next to config.toml."""
    return config_dir() / "secrets"


def use_secret_store(store: SecretStore | None) -> None:
    """Make ``store`` the one keys are read from, without what a removed feature left in it."""
    from yomiflow.infra.llm.keys import set_secret_store
    from yomiflow.infra.secrets.store import SecretStoreError

    set_secret_store(store)
    marker = secrets_dir() / OLD_SIGN_IN_FILE
    # The file exists only where someone signed in, so nobody else's store is asked anything.
    if store is None or store.backend == "session" or not marker.exists():
        return
    try:
        left = [name for name in OLD_SIGN_IN_SECRETS if store.get(name)]
        if not left:  # they are in the store that was chosen before: look again when it is back
            return
        for name in left:
            store.delete(name)
        marker.unlink()
    except (SecretStoreError, OSError) as err:
        logger.warning("chưa xóa được phiên ChatGPT cũ: %s", err)  # tried again at the next start
    else:
        logger.info("đã xóa phiên ChatGPT của bản cũ")


def init_secret_store(ask_password: Callable[[], str] | None = None) -> None:
    """Startup: activate the backend the user chose; none chosen yet → no store, no probe.

    A broken store is reported and left out (keys then come from env/.env as before); it is
    never swapped for another backend behind the user's back (ADR-0010).
    """
    from yomiflow.infra.secrets.backend import VaultLocked, open_saved
    from yomiflow.infra.secrets.store import SecretStoreError

    store: SecretStore | None = None
    try:
        store = open_saved(secrets_dir(), ask_password=ask_password)
    except VaultLocked:
        # `serve`: the vault waits for an explicit unlock (from the UI); setup would not help.
        logger.info("vault chosen but locked; keys come from env/.env until it is unlocked")
    except SecretStoreError as err:
        logger.warning("chưa mở được kho bí mật: %s (chạy `yomiflow secrets setup`)", err)
    use_secret_store(store)


MAX_PASSWORD_LEN = 1024  # keeps a pasted file out of the KDF
MIN_NEW_PASSWORD_LEN = 8  # for a vault being created; an existing one opens with what it has
_unlock_lock = threading.Lock()  # one Argon2id derivation (64 MiB) at a time


class SecretActionError(Exception):
    """The request cannot be done in the current state (no store chosen, wrong kind...)."""


class SecretBusyError(SecretActionError):
    """Another unlock is deriving its key right now."""


class SecretBackendView(BaseModel):
    choice: Literal["keyring", "vault", "session"] | None
    open: bool  # the store chosen is active in this process
    locked: bool  # the vault is chosen but not unlocked in this process
    vault_exists: bool
    probe_backend: str | None
    probe_ok: bool | None


def _check_password(password: str) -> None:
    if not password or len(password) > MAX_PASSWORD_LEN:
        raise coded(
            ValueError(f"mật khẩu chủ phải dài 1 đến {MAX_PASSWORD_LEN} ký tự"),
            "master_password_length",
            max=MAX_PASSWORD_LEN,
        )


def _is_chosen(store: SecretStore, choice: str | None) -> bool:
    """Not once another process chose another store: a key would go where the page does not say."""
    return choice is None or store.backend == choice


def _open_store() -> SecretStore:
    from yomiflow.infra.llm import keys
    from yomiflow.infra.secrets.backend import VaultLocked, load_state

    store = keys.secret_store()
    choice = load_state(secrets_dir()).choice
    if store is not None and _is_chosen(store, choice):
        return store
    if choice == "vault":
        raise coded(VaultLocked("kho mật khẩu đang khóa; mở khóa trước"), "vault_locked")
    if choice:
        raise coded(
            SecretActionError(f"kho đã chọn ({choice}) chưa mở được"),
            "secret_store_not_open",
            store=choice,
        )
    raise coded(SecretActionError("chưa chọn kho bí mật"), "secret_store_not_chosen")


def secret_backend_view() -> SecretBackendView:
    from yomiflow.infra.llm import keys
    from yomiflow.infra.secrets.backend import VAULT_FILE, load_state

    root = secrets_dir()
    state = load_state(root)
    store = keys.secret_store()
    is_open = store is not None and _is_chosen(store, state.choice)
    return SecretBackendView(
        choice=state.choice,
        open=is_open,
        locked=state.choice == "vault" and not is_open,
        vault_exists=(root / VAULT_FILE).exists(),
        probe_backend=state.probe.backend if state.probe else None,
        probe_ok=state.probe.ok if state.probe else None,
    )


def setup_secret_backend(
    choice: Literal["keyring", "vault", "session"] | None, password: str | None = None
) -> SecretBackendView:
    """Same rules as ``yomiflow secrets setup``: an existing vault is unlocked, never re-created;
    a failing keyring raises BackendChoiceNeeded so the UI offers vault/session instead."""
    from yomiflow.infra.llm import keys
    from yomiflow.infra.secrets.backend import (
        VAULT_FILE,
        BackendState,
        load_state,
        save_state,
        setup,
    )

    if choice == "vault" or password:
        _check_password(password or "")
    if (
        choice == "vault"
        and not (secrets_dir() / VAULT_FILE).exists()
        and len(password or "") < MIN_NEW_PASSWORD_LEN
    ):
        raise coded(
            ValueError(f"mật khẩu chủ mới cần ít nhất {MIN_NEW_PASSWORD_LEN} ký tự"),
            "master_password_short",
            min=MIN_NEW_PASSWORD_LEN,
        )
    if not _unlock_lock.acquire(blocking=False):
        raise coded(SecretBusyError("đang mở kho bí mật, thử lại sau"), "secret_busy_open")
    try:
        current = keys.secret_store()
        state = load_state(secrets_dir())
        if (choice or state.choice) == "session" and (
            current is not None and current.backend == "session"
        ):
            # A new SessionStore is empty: "check again" or a double submit must not wipe keys.
            if state.choice != "session":
                save_state(secrets_dir(), BackendState("session", state.probe))
            return secret_backend_view()
        use_secret_store(setup(secrets_dir(), choice, password=password or None))
    finally:
        _unlock_lock.release()
    return secret_backend_view()


def unlock_vault(password: str) -> SecretBackendView:
    from yomiflow.infra.secrets.backend import load_state, open_saved

    if load_state(secrets_dir()).choice != "vault":
        raise coded(SecretActionError("kho đã chọn không phải vault"), "vault_not_chosen")
    _check_password(password)
    if not _unlock_lock.acquire(blocking=False):
        raise coded(SecretBusyError("đang mở khóa, thử lại sau"), "secret_busy_unlock")
    try:
        use_secret_store(open_saved(secrets_dir(), password=password))
    finally:
        _unlock_lock.release()
    logger.info("vault unlocked")
    return secret_backend_view()


def lock_vault() -> SecretBackendView:
    """Forget the unlocked vault in this process; runners already built keep their key."""
    from yomiflow.infra.llm import keys
    from yomiflow.infra.secrets.backend import load_state

    if load_state(secrets_dir()).choice != "vault":
        raise coded(SecretActionError("chỉ vault mới khóa được"), "vault_only_lock")
    # Waits for a running unlock (one key derivation): otherwise it would finish after this
    # and leave the vault open while the UI shows it locked.
    with _unlock_lock:
        keys.set_secret_store(None)
    return secret_backend_view()
