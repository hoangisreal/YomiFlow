"""Encrypted secrets vault: Argon2id + AES-256-GCM, versioned header as AAD (ADR-0010)."""

import os
import stat
from pathlib import Path

import pytest

from yomiflow.infra.secrets import vault as vault_mod
from yomiflow.infra.secrets.vault import (
    DEFAULT_PARAMS,
    KdfParams,
    Vault,
    VaultError,
    WrongPasswordError,
)

# Cheap KDF for speed; one test below pins the production defaults.
FAST = KdfParams(memory_kib=8 * 1024, iterations=1, lanes=1)


def test_roundtrip_and_reopen(tmp_path: Path) -> None:
    path = tmp_path / "secrets.vault"
    v = Vault.create(path, "mật khẩu chủ", FAST)
    v.set("deepseek", "sk-abc")
    v.set("chatgpt", "x" * 5000)  # OAuth tokens can be long
    again = Vault.unlock(path, "mật khẩu chủ")
    assert again.get("deepseek") == "sk-abc"
    assert again.get("chatgpt") == "x" * 5000
    assert again.names() == ["chatgpt", "deepseek"]
    again.delete("deepseek")
    assert Vault.unlock(path, "mật khẩu chủ").get("deepseek") is None


def test_secret_is_not_on_disk_in_clear(tmp_path: Path) -> None:
    path = tmp_path / "secrets.vault"
    Vault.create(path, "pw", FAST).set("k", "sk-very-secret-value")
    assert b"sk-very-secret-value" not in path.read_bytes()


def test_wrong_password(tmp_path: Path) -> None:
    path = tmp_path / "secrets.vault"
    Vault.create(path, "right", FAST).set("k", "v")
    with pytest.raises(WrongPasswordError):
        Vault.unlock(path, "wrong")


def test_tampered_header_is_rejected(tmp_path: Path) -> None:
    # The header is AAD: weakening the stored KDF params must break decryption, not be obeyed.
    path = tmp_path / "secrets.vault"
    Vault.create(path, "pw", FAST).set("k", "v")
    raw = bytearray(path.read_bytes())
    raw[11] ^= 0x02  # iterations 1 -> 3 (header bytes 8..11, big-endian)
    path.write_bytes(bytes(raw))
    with pytest.raises(VaultError):
        Vault.unlock(path, "pw")


def test_absurd_kdf_params_are_refused_before_deriving(tmp_path: Path) -> None:
    # A planted vault must not make us burn minutes of CPU or GBs of RAM.
    path = tmp_path / "secrets.vault"
    Vault.create(path, "pw", FAST).set("k", "v")
    raw = bytearray(path.read_bytes())
    raw[8] = 0xFF  # iterations ~4 billion
    path.write_bytes(bytes(raw))
    with pytest.raises(VaultError, match="KDF"):
        Vault.unlock(path, "pw")


def test_tampered_ciphertext_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "secrets.vault"
    Vault.create(path, "pw", FAST).set("k", "v")
    raw = bytearray(path.read_bytes())
    raw[-1] ^= 0x01
    path.write_bytes(bytes(raw))
    with pytest.raises(VaultError):
        Vault.unlock(path, "pw")


def test_not_a_vault(tmp_path: Path) -> None:
    path = tmp_path / "secrets.vault"
    path.write_bytes(b"hello")
    with pytest.raises(VaultError, match="không phải kho mật khẩu"):
        Vault.unlock(path, "pw")


def test_create_refuses_to_overwrite(tmp_path: Path) -> None:
    path = tmp_path / "secrets.vault"
    Vault.create(path, "pw", FAST)
    with pytest.raises(VaultError, match="đã có"):
        Vault.create(path, "other", FAST)


def test_atomic_write_leaves_no_temp_files(tmp_path: Path) -> None:
    path = tmp_path / "secrets.vault"
    v = Vault.create(path, "pw", FAST)
    for i in range(3):
        v.set(f"k{i}", "v")
    # The .lock file is the cross-process write lock, never a leftover temp file.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["secrets.vault", "secrets.vault.lock"]


def test_two_sessions_on_one_vault_keep_each_others_keys(tmp_path: Path) -> None:
    # Audit 2026-12-13: the app and `yomiflow secrets set` each wrote their own snapshot back,
    # so the second write silently dropped the key the first one had just added.
    path = tmp_path / "secrets.vault"
    Vault.create(path, "pw", FAST)
    app, cli = Vault.unlock(path, "pw"), Vault.unlock(path, "pw")
    cli.set("DEEPSEEK_API_KEY", "sk-cli")
    app.set("GEMINI_API_KEY", "g-app")
    assert app.get("DEEPSEEK_API_KEY") == "sk-cli"  # the app sees the other session's key
    cli.delete("GEMINI_API_KEY")
    assert app.names() == ["DEEPSEEK_API_KEY"]
    assert Vault.unlock(path, "pw").names() == ["DEEPSEEK_API_KEY"]


def test_a_damaged_vault_is_not_reported_as_a_wrong_password(tmp_path: Path) -> None:
    path = tmp_path / "secrets.vault"
    v = Vault.create(path, "pw", FAST)
    v.set("k", "v")
    raw = bytearray(path.read_bytes())
    raw[-1] ^= 0xFF  # a half-synced copy: same header, broken body
    path.write_bytes(bytes(raw))
    with pytest.raises(VaultError, match="không còn đọc được") as err:
        v.set("k2", "v")
    assert not isinstance(err.value, WrongPasswordError)


def test_a_vault_recreated_elsewhere_is_not_overwritten(tmp_path: Path) -> None:
    path = tmp_path / "secrets.vault"
    Vault.create(path, "old", FAST)
    stale = Vault.unlock(path, "old")
    path.unlink()
    Vault.create(path, "new", FAST).set("k", "kept")
    with pytest.raises(VaultError, match="mở khóa lại"):
        stale.set("k2", "v")
    assert Vault.unlock(path, "new").get("k") == "kept"


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_file_is_private(tmp_path: Path) -> None:
    path = tmp_path / "secrets.vault"
    Vault.create(path, "pw", FAST).set("k", "v")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_default_params_are_the_planned_ones(tmp_path: Path) -> None:
    assert KdfParams(memory_kib=64 * 1024, iterations=3, lanes=4) == DEFAULT_PARAMS
    path = tmp_path / "secrets.vault"
    Vault.create(path, "pw").set("k", "v")
    assert Vault.unlock(path, "pw").params == DEFAULT_PARAMS


def test_replace_retries_while_windows_holds_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Defender/indexer briefly open the vault without delete sharing -> WinError 5/32.
    path = tmp_path / "secrets.vault"
    v = Vault.create(path, "pw", FAST)
    real, fails = os.replace, [2]

    def flaky(src: str, dst: str) -> None:
        if fails[0]:
            fails[0] -= 1
            raise PermissionError(32, "in use")
        real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    monkeypatch.setattr(vault_mod, "REPLACE_BACKOFF_S", 0.0)
    v.set("k", "v")
    assert Vault.unlock(path, "pw").get("k") == "v"


def test_failed_save_keeps_memory_equal_to_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "secrets.vault"
    v = Vault.create(path, "pw", FAST)
    v.set("old", "1")

    def locked(src: str, dst: str) -> None:
        raise PermissionError(32, "in use")

    monkeypatch.setattr(os, "replace", locked)
    monkeypatch.setattr(vault_mod, "REPLACE_BACKOFF_S", 0.0)
    with pytest.raises(VaultError, match="không ghi được"):
        v.set("new", "2")
    with pytest.raises(VaultError):
        v.delete("old")
    assert v.get("new") is None and v.get("old") == "1"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["secrets.vault", "secrets.vault.lock"]


def test_create_never_clobbers_a_vault_made_concurrently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "secrets.vault"
    real = vault_mod._derive

    def racing(password: str, salt: bytes, params: KdfParams) -> bytes:
        # Another process creates its vault after our exists() check, during the slow KDF.
        path.write_bytes(b"their vault")
        return real(password, salt, params)

    monkeypatch.setattr(vault_mod, "_derive", racing)
    with pytest.raises(VaultError, match="đã có"):
        Vault.create(path, "pw", FAST)
    assert path.read_bytes() == b"their vault"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["secrets.vault"]
