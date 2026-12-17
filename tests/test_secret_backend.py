"""Choosing the secret backend: keyring when it works, else the user's pick; never silent."""

import json
import os
from pathlib import Path

import pytest
from keyring.backends import fail
from test_keyring_probe import BrokenKeyring, DictKeyring

from yomiflow.secrets.backend import (
    BackendChoiceNeeded,
    VaultLocked,
    load_state,
    open_saved,
    setup,
)
from yomiflow.secrets.keyring_store import KeyringStore
from yomiflow.secrets.store import SecretStoreError, SessionStore
from yomiflow.secrets.vault import KdfParams, Vault

FAST = KdfParams(memory_kib=64, iterations=1, lanes=1)


class CountingKeyring(DictKeyring):
    def __init__(self, limit: int | None = None) -> None:
        super().__init__(limit)
        self.writes = 0

    def set_password(self, service: str, username: str, password: str) -> None:
        self.writes += 1
        super().set_password(service, username, password)


def test_nothing_chosen_means_no_store_and_no_probe(tmp_path: Path) -> None:
    kr = CountingKeyring()
    assert open_saved(tmp_path, kr=kr) is None
    assert kr.writes == 0
    assert not (tmp_path / "backend.json").exists()


def test_setup_picks_a_working_keyring_and_caches_the_probe(tmp_path: Path) -> None:
    kr = CountingKeyring(limit=1280)
    store = setup(tmp_path, kr=kr)
    assert isinstance(store, KeyringStore) and store.max_size == 1024
    state = load_state(tmp_path)
    assert state.choice == "keyring"
    assert state.probe is not None and state.probe.ok and state.probe.max_size == 1024
    if os.name == "posix":
        assert (tmp_path / "backend.json").stat().st_mode & 0o077 == 0
    assert (
        "max_size" in json.loads((tmp_path / "backend.json").read_text(encoding="utf-8"))["probe"]
    )
    writes = kr.writes
    again = open_saved(tmp_path, kr=kr)
    assert isinstance(again, KeyringStore) and again.max_size == 1024
    assert kr.writes == writes  # the cached probe is reused: no test secrets at every start


def test_keyring_backend_change_is_probed_again(tmp_path: Path) -> None:
    setup(tmp_path, kr=DictKeyring())
    renamed = CountingKeyring()  # another backend class than the one probed at setup
    store = open_saved(tmp_path, kr=renamed)
    assert isinstance(store, KeyringStore)
    assert renamed.writes > 0
    probe = load_state(tmp_path).probe
    assert probe is not None and probe.backend.endswith("CountingKeyring")


def test_unusable_keyring_asks_the_user(tmp_path: Path) -> None:
    with pytest.raises(BackendChoiceNeeded) as info:
        setup(tmp_path, kr=fail.Keyring())  # type: ignore[no-untyped-call]
    assert not info.value.probe.ok
    assert load_state(tmp_path).choice is None  # nothing chosen on the user's behalf


def test_chosen_keyring_that_breaks_is_not_downgraded(tmp_path: Path) -> None:
    setup(tmp_path, kr=DictKeyring())

    class Broken(BrokenKeyring):
        pass

    with pytest.raises(BackendChoiceNeeded):
        open_saved(tmp_path, kr=Broken())
    assert load_state(tmp_path).choice == "keyring"


def test_session_choice(tmp_path: Path) -> None:
    store = setup(tmp_path, "session", kr=fail.Keyring())  # type: ignore[no-untyped-call]
    assert isinstance(store, SessionStore)
    assert isinstance(open_saved(tmp_path), SessionStore)


def test_vault_choice_creates_then_unlocks(tmp_path: Path) -> None:
    store = setup(tmp_path, "vault", password="correct horse", kdf=FAST)
    assert isinstance(store, Vault)
    store.set("DEEPSEEK_API_KEY", "sk-test-123456")
    with pytest.raises(VaultLocked):
        open_saved(tmp_path)
    again = open_saved(tmp_path, password="correct horse")
    assert isinstance(again, Vault) and again.get("DEEPSEEK_API_KEY") == "sk-test-123456"
    with pytest.raises(SecretStoreError):
        open_saved(tmp_path, password="wrong")


def test_vault_needs_a_password(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        setup(tmp_path, "vault")
    assert load_state(tmp_path).choice is None


def test_damaged_state_file_is_an_error_not_a_silent_reset(tmp_path: Path) -> None:
    (tmp_path / "backend.json").write_text("{oops", encoding="utf-8")
    with pytest.raises(SecretStoreError):
        open_saved(tmp_path)


def test_setup_without_a_choice_keeps_the_vault(tmp_path: Path) -> None:
    setup(tmp_path, "vault", password="pw-123456", kdf=FAST)
    with pytest.raises(ValueError):
        setup(tmp_path, kr=DictKeyring())  # would have flipped to a working keyring
    assert load_state(tmp_path).choice == "vault"
    assert isinstance(setup(tmp_path, password="pw-123456"), Vault)


def test_vault_errors_are_secret_store_errors() -> None:
    from yomiflow.secrets.vault import VaultError, WrongPasswordError

    assert issubclass(VaultError, SecretStoreError)
    assert issubclass(WrongPasswordError, SecretStoreError)


def test_a_failed_prompt_is_remembered() -> None:
    from yomiflow.secrets.backend import DeferredStore

    calls: list[int] = []

    def opener() -> SessionStore:
        calls.append(1)
        raise EOFError

    store = DeferredStore("vault", opener)
    for _ in range(2):
        with pytest.raises(VaultLocked):
            store.get("X")
    assert calls == [1]
