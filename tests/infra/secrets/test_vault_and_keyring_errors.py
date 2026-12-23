"""Corrupt-file, tamper, version and I/O failure paths for Vault and KeyringStore."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from support.keyring import BrokenKeyring, DictKeyring

from yomiflow.infra.secrets import vault
from yomiflow.infra.secrets.keyring_store import BLOB_PREFIX, SERVICE, KeyringStore
from yomiflow.infra.secrets.store import SecretStoreError
from yomiflow.infra.secrets.vault import KdfParams, Vault, VaultError
from yomiflow.shared.errors import code_of

FAST = KdfParams(memory_kib=64, iterations=1, lanes=1)


def _code(err: BaseException) -> str | None:
    found = code_of(err)
    return found[0] if found else None


def test_vault_read_and_decrypt_reject_missing_corrupt_future_version_and_non_dict(
    tmp_path: Path,
) -> None:
    # Unreadable (missing file)
    with pytest.raises(VaultError) as missing:
        Vault.unlock(tmp_path / "missing.vault", "pw")
    assert _code(missing.value) == "vault_unreadable"

    # Bad magic / truncated header
    bad_magic = tmp_path / "not.vault"
    bad_magic.write_bytes(b"NOT_A_VAULT")
    with pytest.raises(VaultError) as not_v:
        Vault.unlock(bad_magic, "pw")
    assert _code(not_v.value) == "vault_not_vault"

    # Unsupported future version
    vpath = tmp_path / "real.vault"
    Vault.create(vpath, "pw-123456", FAST)
    raw = bytearray(vpath.read_bytes())
    raw[3] = 99  # bump version byte in header
    future = tmp_path / "future.vault"
    future.write_bytes(bytes(raw))
    with pytest.raises(VaultError) as ver:
        Vault.unlock(future, "pw-123456")
    assert code_of(ver.value) == ("vault_version", {"version": 99})

    # Valid AES-GCM ciphertext carrying non-dict JSON -> vault_malformed
    key = AESGCM.generate_key(256)
    salt = b"s" * 16
    nonce = os.urandom(12)
    header = vault._HEADER.pack(vault.MAGIC, vault.VERSION, 64, 1, 1, salt, nonce)
    ct = AESGCM(key).encrypt(nonce, json.dumps(["not", "a", "dict"]).encode(), header)
    with pytest.raises(VaultError) as malformed:
        vault._decrypt(header + ct, key)
    assert _code(malformed.value) == "vault_malformed"


def test_keyring_store_handles_corrupt_markers_blobs_and_write_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kr = DictKeyring(limit=128)
    store = KeyringStore(kr, max_size=64, blob_dir=tmp_path / "blobs")

    # Empty name/value rejected
    with pytest.raises(ValueError):
        store.set("", "abc")
    with pytest.raises(ValueError):
        store.set("K", "")

    # Corrupt marker syntax in keyring -> secret_damaged
    kr.store[(SERVICE, "BAD_MARKER")] = f"{BLOB_PREFIX}not-valid"
    with pytest.raises(SecretStoreError) as bad_m:
        store.get("BAD_MARKER")
    assert _code(bad_m.value) == "secret_damaged"

    # Marker pointing at a directory (OSError on read_bytes) -> secret_blob_unreadable
    blob_id = "a" * 32
    key_b64 = base64.urlsafe_b64encode(os.urandom(32)).decode()
    (tmp_path / "blobs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "blobs" / f"{blob_id}.blob").mkdir()
    kr.store[(SERVICE, "DIR_BLOB")] = f"{BLOB_PREFIX}{blob_id}:{key_b64}"
    with pytest.raises(SecretStoreError) as unreadable:
        store.get("DIR_BLOB")
    assert _code(unreadable.value) == "secret_blob_unreadable"

    # Blob shorter than header+nonce+tag -> secret_damaged
    short_id = "b" * 32
    (tmp_path / "blobs" / f"{short_id}.blob").write_bytes(b"short")
    kr.store[(SERVICE, "SHORT_BLOB")] = f"{BLOB_PREFIX}{short_id}:{key_b64}"
    with pytest.raises(SecretStoreError) as short_err:
        store.get("SHORT_BLOB")
    assert _code(short_err.value) == "secret_damaged"

    # Failed keyring write during _set_blob removes the newly written orphan blob.
    broken = KeyringStore(BrokenKeyring(), max_size=16, blob_dir=tmp_path / "orphan_blobs")
    with pytest.raises(SecretStoreError) as write_err:
        broken.set("BIG", "x" * 100)
    assert _code(write_err.value) == "keyring_write_failed"
    assert list((tmp_path / "orphan_blobs").glob("*.blob")) == []

    # Failed atomic write during _set_blob -> secret_blob_unwritable.
    def fail_atomic(*_a: object, **_k: object) -> None:
        raise OSError("no space")

    monkeypatch.setattr("yomiflow.infra.secrets.keyring_store._atomic_write", fail_atomic)
    with pytest.raises(SecretStoreError) as blob_err:
        store.set("BIG2", "y" * 100)
    assert _code(blob_err.value) == "secret_blob_unwritable"
