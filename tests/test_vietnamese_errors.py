"""Errors and warnings a person reads are Vietnamese (CLI) and coded for the app (ADR-0011).

A new-user trial of 0.1.0 saw English mixed into Vietnamese messages: the missing-key error,
the keyring probe, the paid-command confirmation and the CLI's "error:" prefixes. These tests
pin the Vietnamese wording where it matters and keep the ``--json`` contract (``type`` names and
exit codes) unchanged.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from yomiflow.errors import code_of
from yomiflow.llm import keys
from yomiflow.llm.errors import MissingAPIKeyError


def _code(err: BaseException) -> str | None:
    found = code_of(err)
    return found[0] if found else None


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


# --------------------------------------------------------------------------- API keys
def test_missing_key_is_vietnamese_names_the_variable_and_is_coded() -> None:
    with pytest.raises(MissingAPIKeyError) as err:
        keys.resolve_key("YF_TEST_KEY", who="deepseek")
    text = str(err.value)
    assert text.startswith("chưa có khóa API cho deepseek")
    assert "YF_TEST_KEY" in text and "yomiflow secrets set YF_TEST_KEY" in text
    assert "no API key" not in text and " set " not in text.replace("secrets set", "")
    assert code_of(err.value) == ("api_key_missing", {"who": "deepseek", "env": "YF_TEST_KEY"})


@pytest.mark.parametrize(
    ("cmd", "code", "words"),
    [
        (_py("pass"), "api_key_cmd_no_output", "không in ra"),
        (_py("import sys; sys.exit(3)"), "api_key_cmd_failed", "mã thoát 3"),
        (["/nonexistent/yomiflow-key-helper"], "api_key_cmd_not_run", "không chạy được"),
    ],
)
def test_a_failing_key_command_is_vietnamese_and_coded(
    cmd: list[str], code: str, words: str
) -> None:
    with pytest.raises(MissingAPIKeyError) as err:
        keys.resolve_key(None, cmd, who="t")
    assert words in str(err.value)
    assert _code(err.value) == code


def test_an_empty_key_command_is_coded() -> None:
    with pytest.raises(MissingAPIKeyError) as err:
        keys.resolve_key(None, "   ", who="t")
    assert "trống" in str(err.value) and _code(err.value) == "api_key_cmd_empty"


def _json_rows(out: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in out.splitlines() if line.strip()]


# --------------------------------------------------------------------------- secret store
def test_an_insecure_keyring_is_vietnamese_and_coded(tmp_path: Path) -> None:
    from keyring.backends import fail

    from yomiflow.secrets.backend import BackendChoiceNeeded, setup
    from yomiflow.secrets.keyring_store import probe

    result = probe(fail.Keyring())  # type: ignore[no-untyped-call]
    assert not result.ok and result.error == "máy không có kho khóa an toàn của hệ điều hành"
    with pytest.raises(BackendChoiceNeeded) as err:
        setup(tmp_path, kr=fail.Keyring())  # type: ignore[no-untyped-call]
    assert "no secure" not in str(err.value)
    found = code_of(err.value)
    assert found is not None and found[0] == "keyring_insecure"
    assert "fail.Keyring" in str(found[1]["backend"])


def test_vault_errors_are_vietnamese_and_coded(tmp_path: Path) -> None:
    from yomiflow.secrets.vault import KdfParams, Vault, VaultError, WrongPasswordError

    fast = KdfParams(memory_kib=64, iterations=1, lanes=1)
    path = tmp_path / "v.vault"
    Vault.create(path, "pw", fast)
    with pytest.raises(VaultError) as exists:
        Vault.create(path, "pw", fast)
    assert "đã có" in str(exists.value) and _code(exists.value) == "vault_exists"
    with pytest.raises(WrongPasswordError) as wrong:
        Vault.unlock(path, "nope")
    assert "sai mật khẩu chủ" in str(wrong.value)
    assert _code(wrong.value) == "wrong_master_password"
    junk = tmp_path / "junk.vault"
    junk.write_bytes(b"not a vault at all, just bytes......")
    with pytest.raises(VaultError) as bad:
        Vault.unlock(junk, "pw")
    assert "không phải kho mật khẩu" in str(bad.value) and _code(bad.value) == "vault_not_vault"


def test_keyring_call_failures_are_vietnamese_and_coded(tmp_path: Path) -> None:
    import keyring.backend
    import keyring.errors

    from yomiflow.secrets.keyring_store import KeyringStore
    from yomiflow.secrets.store import SecretStoreError

    class Locked(keyring.backend.KeyringBackend):
        priority = 1

        def get_password(self, service: str, username: str) -> str | None:
            raise keyring.errors.KeyringLocked("locked")

        def set_password(self, service: str, username: str, password: str) -> None:
            raise keyring.errors.KeyringLocked("locked")

        def delete_password(self, service: str, username: str) -> None:
            raise keyring.errors.KeyringLocked("locked")

    store = KeyringStore(Locked(), 1024, tmp_path / "blobs")  # type: ignore[no-untyped-call]
    with pytest.raises(SecretStoreError) as err:
        store.get("K")
    assert str(err.value) == "không đọc được kho khóa hệ điều hành (KeyringLocked)"
    assert code_of(err.value) == ("keyring_read_failed", {"reason": "KeyringLocked"})
