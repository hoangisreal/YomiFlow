"""Secret store backends: RAM-only session, vault adapter, keyring with encrypted blobs (§3.5)."""

import os
import stat
from pathlib import Path

import pytest
from support.keyring import BrokenKeyring, DictKeyring

from yomiflow.infra.secrets.keyring_store import BLOB_PREFIX, SERVICE, KeyringStore
from yomiflow.infra.secrets.store import SecretStore, SecretStoreError, SessionStore
from yomiflow.infra.secrets.vault import KdfParams, Vault

FAST = KdfParams(memory_kib=8 * 1024, iterations=1, lanes=1)


def test_session_store_keeps_secrets_in_memory_only(tmp_path: Path) -> None:
    store: SecretStore = SessionStore()
    assert store.backend == "session"
    assert store.get("DEEPSEEK_API_KEY") is None
    store.set("DEEPSEEK_API_KEY", "sk-session-0123")
    assert store.get("DEEPSEEK_API_KEY") == "sk-session-0123"
    store.delete("DEEPSEEK_API_KEY")
    store.delete("DEEPSEEK_API_KEY")  # deleting a missing name is not an error
    assert store.get("DEEPSEEK_API_KEY") is None
    assert SessionStore().get("DEEPSEEK_API_KEY") is None  # nothing shared between stores
    assert list(tmp_path.iterdir()) == []


def test_session_store_rejects_empty_names_and_values() -> None:
    store = SessionStore()
    with pytest.raises(ValueError):
        store.set("", "x")
    with pytest.raises(ValueError):
        store.set("K", "")


# ------------------------------------------------------------------ vault as a store
def test_vault_is_a_secret_store(tmp_path: Path) -> None:
    store: SecretStore = Vault.create(tmp_path / "secrets.vault", "pw", FAST)
    assert store.backend == "vault"
    store.set("K", "sk-vault-0123")
    assert store.get("K") == "sk-vault-0123"


# ------------------------------------------------------------------ keyring + blobs
LONG = "eyJ" + "a" * 3000  # an OAuth token longer than Windows' 1024-char credential cap


def _store(tmp_path: Path, kr: DictKeyring | None = None) -> tuple[KeyringStore, DictKeyring]:
    kr = kr or DictKeyring(limit=1280)
    return KeyringStore(kr, max_size=1024, blob_dir=tmp_path / "blobs"), kr


def _blobs(tmp_path: Path) -> list[Path]:
    d = tmp_path / "blobs"
    return sorted(d.iterdir()) if d.exists() else []


def test_keyring_short_secret_goes_straight_into_the_keyring(tmp_path: Path) -> None:
    store, kr = _store(tmp_path)
    assert store.backend == "keyring"
    store.set("DEEPSEEK_API_KEY", "sk-short-0123")
    assert kr.store[(SERVICE, "DEEPSEEK_API_KEY")] == "sk-short-0123"
    assert store.get("DEEPSEEK_API_KEY") == "sk-short-0123"
    assert _blobs(tmp_path) == []
    assert store.get("missing") is None


def test_keyring_long_secret_becomes_an_encrypted_blob(tmp_path: Path) -> None:
    store, kr = _store(tmp_path)
    store.set("chatgpt", LONG)
    entry = kr.store[(SERVICE, "chatgpt")]
    assert len(entry) < 1024 and LONG not in entry
    [blob] = _blobs(tmp_path)
    assert b"aaaaaaaa" not in blob.read_bytes()
    if os.name == "posix":
        assert stat.S_IMODE(blob.stat().st_mode) == 0o600
    assert store.get("chatgpt") == LONG
    # A fresh store on the same keyring + dir reads it back (nothing cached in memory).
    assert _store(tmp_path, kr)[0].get("chatgpt") == LONG


def test_keyring_replacing_and_deleting_blobs_leaves_no_orphans(tmp_path: Path) -> None:
    store, kr = _store(tmp_path)
    store.set("chatgpt", LONG)
    first = _blobs(tmp_path)
    store.set("chatgpt", LONG + "b")
    assert len(_blobs(tmp_path)) == 1 and _blobs(tmp_path) != first
    assert store.get("chatgpt") == LONG + "b"
    store.set("chatgpt", "now-short-0123")
    assert _blobs(tmp_path) == []
    store.set("chatgpt", LONG)
    store.delete("chatgpt")
    store.delete("chatgpt")
    assert _blobs(tmp_path) == [] and (SERVICE, "chatgpt") not in kr.store


def test_keyring_value_that_looks_like_a_blob_marker_round_trips(tmp_path: Path) -> None:
    store, _kr = _store(tmp_path)
    tricky = BLOB_PREFIX + "not-really"
    store.set("K", tricky)
    assert store.get("K") == tricky


def test_keyring_tampered_or_swapped_blob_is_refused(tmp_path: Path) -> None:
    store, kr = _store(tmp_path)
    store.set("a", LONG)
    store.set("b", LONG + "b")
    [blob_a] = [p for p in _blobs(tmp_path) if p.stem in kr.store[(SERVICE, "a")]]
    data = bytearray(blob_a.read_bytes())
    data[-1] ^= 1
    blob_a.write_bytes(bytes(data))
    with pytest.raises(SecretStoreError):
        store.get("a")
    # b's keyring entry now points at a's (intact) blob: the name is bound in, so it fails.
    data[-1] ^= 1
    blob_a.write_bytes(bytes(data))
    kr.store[(SERVICE, "b")] = kr.store[(SERVICE, "a")]
    with pytest.raises(SecretStoreError):
        store.get("b")
    assert store.get("a") == LONG


def test_keyring_marker_cannot_point_outside_the_blob_dir(tmp_path: Path) -> None:
    store, kr = _store(tmp_path)
    kr.store[(SERVICE, "K")] = BLOB_PREFIX + "../../etc/passwd:" + "A" * 44
    with pytest.raises(SecretStoreError, match="hỏng"):
        store.get("K")


def test_keyring_missing_blob_file_is_an_error_not_a_missing_key(tmp_path: Path) -> None:
    store, _kr = _store(tmp_path)
    store.set("K", LONG)
    for blob in _blobs(tmp_path):
        blob.unlink()
    with pytest.raises(SecretStoreError):
        store.get("K")
    store.delete("K")  # still deletable


@pytest.mark.parametrize("size", [0, 4, 9, 27])
def test_keyring_truncated_blob_is_a_store_error(tmp_path: Path, size: int) -> None:
    store, _kr = _store(tmp_path)
    store.set("K", LONG)
    [blob] = _blobs(tmp_path)
    blob.write_bytes(blob.read_bytes()[:size])
    with pytest.raises(SecretStoreError, match="hỏng"):
        store.get("K")


def test_keyring_get_follows_a_concurrent_replace(tmp_path: Path) -> None:
    # Another thread/process swaps the blob between our keyring read and our file read.
    store, kr = _store(tmp_path)
    store.set("K", LONG)
    stale = kr.store[(SERVICE, "K")]
    other = KeyringStore(kr, max_size=1024, blob_dir=tmp_path / "blobs")
    reads = iter([stale])
    real = kr.get_password

    def racing_get(service: str, username: str) -> str | None:
        first = next(reads, None)
        if first is not None:
            other.set("K", LONG + "new")  # replaces and unlinks the blob `stale` names
            return first
        return real(service, username)

    kr.get_password = racing_get  # type: ignore[method-assign]
    assert store.get("K") == LONG + "new"


def test_keyring_old_blob_that_cannot_be_removed_does_not_fail_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _kr = _store(tmp_path)
    store.set("K", LONG)

    def held(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError(13, "in use")  # Defender / indexer on Windows

    monkeypatch.setattr(Path, "unlink", held)
    store.set("K", "short-0123456")
    store.delete("K")
    monkeypatch.undo()
    assert store.get("K") is None


def test_keyring_failures_are_typed_and_never_echo_the_value(tmp_path: Path) -> None:
    store, _kr = _store(tmp_path, BrokenKeyring())
    with pytest.raises(SecretStoreError) as info:
        store.set("K", "sk-broken-0123")
    assert "sk-broken-0123" not in str(info.value)
    with pytest.raises(SecretStoreError):
        store.set("K", LONG)
    assert _blobs(tmp_path) == []  # the blob written first is removed again


def test_keyring_open_refuses_an_unusable_backend(tmp_path: Path) -> None:
    from keyring.backends import fail

    with pytest.raises(SecretStoreError, match="không có kho khóa an toàn"):
        KeyringStore.open(tmp_path / "blobs", fail.Keyring())  # type: ignore[no-untyped-call]
    store = KeyringStore.open(tmp_path / "blobs", DictKeyring(limit=1280))
    assert store.max_size == 1024
